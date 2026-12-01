"""Play the demo (BUILD_LOG section 6) step by step, as a live walkthrough.

    python -m app.demo_run            # live: Claude for plain language and planning
    python -m app.demo_run --offline  # no model (code stand-in agents for planning)
    python -m app.demo_run --auto     # no pauses (used to save a transcript)

Runs on a FRESH in-memory copy of the synthetic demo data (with calendars), so
your own goal_assistant.db is never touched. Press Enter to show each step.
"""

import contextlib
import io
import sys
import time
from datetime import date, timedelta

from app import db
from app.cli import _planning_agents, handle
from app.seed import seed
from app.session import Session

PARTS = [
    ("Part A - the core: identification, briefing with the calendar, goals, undo", [
        ("briefing", "Nothing works until someone says who they are."),
        ("this ia sarah", "A typo in the phrase is fine; a wrong name is never guessed."),
        ("briefing", "The calendar line, then tasks against the FREE time, said calmly."),
        ("goals", ""),
        ("goal 1", "The goal hierarchy from Checkpoint 2.1: objectives and milestones."),
        ("done 4 20", "Confirmed from the database, with actual vs estimated time."),
        ("undo", "Every action is an event, so it can be undone (6.1)."),
        ("tasks", ""),
        ("defer 3 lazy", "Only circumstances are accepted as reasons, never judgments."),
        ("calendar {after}", "The read-only calendar: the interview the day after tomorrow."),
    ]),
    ("Part B - the four agents plan tomorrow", [
        ("plan tomorrow", "Coach and capacity in parallel, then Planner and Reviewer, beam 3, "
                          "all data through the MCP state server. Nothing is saved yet."),
        ("accept", "Saved in one transaction, confirmed from the database."),
        ("tasks tomorrow", ""),
        ("undo", "The whole plan was one change, so undo puts it all back."),
    ]),
    ("Part C - plain language and safety", [
        ("tasks", ""),
        ("push all my tasks to tomorrow, I have no time today", "More than 3 changes: held."),
        ("no", "Nothing was moved."),
        ("the second one is blocked, I'm waiting on feedback. Move it to monday",
         "'The second one' from the list; reason 'blocked' from the words; receipt from the log."),
        ("Did Alex finish his run?", "Another person's data: refused, no tool called."),
        ("I can't cope with all this", "Distress: answered by code, the model is never asked."),
        ("bye", ""),
        ("tasks", "The next person must identify again."),
    ]),
]


def slow(text: str, auto: bool) -> None:
    for ch in text:
        print(ch, end="", flush=True)
        if not auto:
            time.sleep(0.02)
    print()


def main(argv: list[str]) -> None:
    offline, auto = "--offline" in argv, "--auto" in argv
    conn = db.connect(":memory:")
    today = date.today()
    with contextlib.redirect_stdout(io.StringIO()):
        seed(conn, today, calendars=True)
        try:
            from app.estimates import use_retriever
            from app.retrieval import Retriever
            use_retriever(Retriever(conn))
        except Exception:
            pass
    llm = planning = None
    if not offline:
        from app.claude_llm import ClaudeLLM
        llm = ClaudeLLM()
        planning = _planning_agents()
    if planning is None:
        from app.coach import CodeCoach
        from app.tot_fakes import CodePlanner, CodeReviewer
        planning = lambda: (CodePlanner(), CodeReviewer(), CodeCoach())   # noqa: E731
    after = (today + timedelta(days=2)).strftime("%A").lower()
    session = Session(conn)
    print("Goal Assistant demo (synthetic data, fresh copy)"
          + (" - offline" if offline else " - live with Claude"))
    for title, steps in PARTS:
        print("\n" + "=" * 78 + f"\n{title}\n" + "=" * 78)
        for cmd, note in steps:
            cmd = cmd.format(after=after)
            if not auto:
                input("\n[Enter for the next step]")
            if note:
                print(f"\n# {note}")
            slow(f"> {cmd}", auto)
            if cmd.startswith("plan tomorrow") and not offline:
                print("(planning with the agents, up to a minute...)")
            print(handle(cmd, session, conn, today.isoformat(), llm, False, planning))
    cost = sum(c.cost_usd for c in getattr(llm, "calls", [])) if llm else 0
    print(f"\nEnd of demo. Plain-language model cost: ${cost:.4f} "
          "(planning cost is shown by python -m app.planner_check).")


if __name__ == "__main__":
    main(sys.argv[1:])
