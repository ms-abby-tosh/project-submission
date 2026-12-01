"""Command-line interface. Run with:  python -m app.cli
                                     python -m app.cli --trace     (show tool calls)
                                     python -m app.cli --offline   (no model at all)

handle() is the "brain": text in, reply out. main() is the typing loop.

Milestone 4c: exact commands ALWAYS go straight to code (free, instant,
and the fallback when the model is down). Only text that isn't a command
goes to the language model (agent.run_turn). Identification ("this is
Sarah") is never handled by the model.
"""

import argparse
import sqlite3
from typing import Callable
from datetime import date
from difflib import SequenceMatcher, get_close_matches
from pathlib import Path

from app import db
from app.text import plural
from app.briefing import (build_briefing, fmt_day, fmt_minutes, number_tasks,
                          open_tasks, task_lines)
from app.parsing import parse_add_task, parse_day
from app.review import (build_history, build_review, carry_forward,
                        complete_message, defer_message, rate_message, tomorrow_of)
from app.planner import Plan, accept_plan, make_plan, plan_text
from app.tot_plan import TotPlan, accept_tot_plan, make_tot_plan
from app.scheduler import (CHECK_EVERY_SECONDS, due_notices, schedule_text, take_waiting,
                           user_today)
from app.undo import undo_last
from app.guardrails import SUPPORT, sensitive_topic
from app.calendar_data import day_summary, import_calendar
from app import security
from app.agent import note_skipped, run_held, run_turn
from app.llm import LLM, LLMError
from app.session import NoActiveUser, Session
from app.weekly import build_week, progress, short_progress, target_text

DB_PATH = Path(__file__).resolve().parent.parent / "goal_assistant.db"

REASON_HELP = "\n".join(f"                                {k:<9} {v}"
                        for k, v in db.REASON_LABELS.items())

HELP = f"""Commands:
  this is <name>              tell me who you are
  briefing                    today's summary
  goals                       list your goals, numbered
  goal <N>                    goal N with its objectives and milestones (2.1 hierarchy)
  add objective <N> <title>   an objective under goal N
  add milestone <N> <title> [by <day>]   a milestone under objective N (from 'goal N')
  target <goal N> <amount> times   weekly target, e.g. 'target 1 3 times a week'
  target <goal N> <minutes> min    e.g. 'target 2 60 min'   ('target 1 off' removes it)
  week                        this week's progress on your targets
  add goal <title>            e.g. 'add goal Learn Spanish'
  add task <title> [date] [minutes] [goal N] [by <deadline>] [priority high|low]
                              e.g. 'add task Tax form tomorrow 30m by friday'
                              date: today (default), tomorrow, a weekday, YYYY-MM-DD
  tasks [day]                 list open tasks, numbered: 'tasks', 'tasks friday'
  priority <N> high|normal|low     change a task's priority
  deadline <N> <day>|off      set or remove a deadline
  done <N> [minutes]          mark task N complete, e.g. 'done 2' or 'done 2 40'
  defer <N> <reason> [date]   move task N (default: tomorrow), e.g. 'defer 3 time'
                              reasons:
{REASON_HELP}
                              date: tomorrow (default), a weekday, YYYY-MM-DD
  cancel <N>                  cancel task N (it stays in your history)
  review                      evening review of your day
  plan tomorrow               propose a plan for tomorrow (nothing saved yet)
  plan basic                  the same, with simple rules only (no planning agents)
  undo                        undo your last change (a saved plan counts as one change)
  calendar [day]              your calendar events and the time left for tasks
  calendar import <file>      read calendars/<file>.ics (read-only; e.g. sarah.ics)
  schedule                    your briefing and review times; 'schedule briefing 07:00'
  timezone <zone>             e.g. 'timezone Europe/London' (times use your own zone)
  accept                      save the plan you were just shown
  carry                       move everything still open to tomorrow
  rate <1-5> [note]           how did today feel? e.g. 'rate 4' or 'rate 2 long day'
  history                     your last 7 rated days
  yes / no                    confirm or skip changes I asked you about
  bye                         sign off (the next person must say who they are)
  help                        show this list
  quit                        close the app

Or just type normally, e.g. "I finished my run" or "push the cover letter to
friday, no time today". Every change is listed under 'What changed'."""

PHRASE_SIMILARITY = 0.85   # "this ia" = 0.86 (accepted), "this was" = 0.80 (not)


class UserError(Exception):
    """A problem with what was typed. The message is shown to the user."""


class UsageError(UserError):
    """The text starts like a command but doesn't have the command's SHAPE
    ("done with my run"). With the model on, it is treated as plain language;
    without it, the usage hint is shown."""


YES_WORDS = {"yes", "y", "yes please", "ok", "okay", "go ahead", "do it", "sure"}
NO_WORDS = {"no", "n", "no thanks", "skip", "don't", "cancel that"}


# ---------- Identification ----------

def parse_identify(text: str) -> str | None:
    """If text looks like "this is <name>" (small typos in the PHRASE allowed),
    return the name. Otherwise return None."""
    words = text.split()
    if len(words) < 3:
        return None
    phrase = " ".join(words[:2]).lower()
    if SequenceMatcher(None, phrase, "this is").ratio() >= PHRASE_SIMILARITY:
        return " ".join(words[2:])
    return None


def _name_suggestion(conn: sqlite3.Connection, name: str) -> str:
    """We never GUESS a name (that could sign in the wrong person),
    but we can suggest one so the user can confirm by retyping it."""
    known = [u["name"] for u in db.list_users(conn)]
    lowered = {k.lower(): k for k in known}
    match = get_close_matches(name.lower(), list(lowered), n=1, cutoff=0.75)
    if match:
        real = lowered[match[0]]
        return f" Did you mean {real}? If so, say 'This is {real}'."
    return ""


# ---------- Helpers for numbered tasks ----------

def _show_tasks(session: Session, conn: sqlite3.Connection, user_id: int,
                today: str, day: str | None = None) -> str:
    """Today (plus older open tasks), or one other day: 'tasks friday'."""
    if day is None or day == today:
        tasks = open_tasks(conn, user_id, today)
        heading, empty = "Open tasks:", "No open tasks right now."
    else:
        tasks = list(db.get_tasks_for_date(conn, user_id, day))
        heading = f"Open tasks for {fmt_day(day)}:"
        empty = f"Nothing planned for {fmt_day(day)}."
    session.task_numbers = number_tasks(tasks)
    if not tasks:
        return empty
    return heading + "\n" + "\n".join(task_lines(conn, user_id, tasks, today))


def _pick_task(session: Session, number_text: str) -> int:
    """Turn the number the user typed into a task_id from THEIR last list."""
    try:
        n = int(number_text)
    except ValueError:
        raise UsageError("Please give the task number, e.g. 'done 2'.")
    if not session.task_numbers:
        raise UserError("Say 'tasks' first, so we're looking at the same list.")
    if n not in session.task_numbers:
        raise UserError(f"There's no task {n} in the list. Say 'tasks' to see it again.")
    return session.task_numbers[n]


def _parse_minutes(text: str) -> int:
    try:
        minutes = int(text)
    except ValueError:
        raise UserError("Minutes should be a number, e.g. 'done 2 40'.")
    if minutes <= 0:
        raise UserError("Minutes should be more than 0.")
    return minutes


def _parse_when(text: str | None, today: str) -> str:
    if text is None:
        return tomorrow_of(today)
    day = parse_day(text, today)
    if day is None:
        raise UserError("Date should be 'tomorrow', a weekday like 'friday', "
                        "or look like 2026-11-20.")
    return day


# ---------- Helpers for goals ----------

def _show_goals(session: Session, conn: sqlite3.Connection, user_id: int) -> str:
    goals = db.get_goals(conn, user_id)
    session.goal_numbers = {i: g["goal_id"] for i, g in enumerate(goals, start=1)}
    if not goals:
        return "No goals yet. Add one with 'add goal <title>'."
    targets = {t["goal_id"]: t for t in db.get_weekly_targets(conn, user_id)}
    lines = ["Your goals:"]
    for i, g in enumerate(goals, start=1):
        line = f"  {i}. {g['title']}"
        if g["goal_id"] in targets:
            line += f" (target: {target_text(targets[g['goal_id']])})"
        lines.append(line)
    return "\n".join(lines)


TIMES_WORDS = {"times", "time", "x", "tasks", "task", "sessions", "session"}
MIN_WORDS = {"min", "mins", "minutes", "minute", "m"}


def _set_target(session: Session, conn: sqlite3.Connection, user_id: int,
                words: list[str], today: str) -> str:
    # Allow a friendly ending: 'a week', 'per week', 'each week'
    if words[-2:] in (["a", "week"], ["per", "week"], ["each", "week"]):
        words = words[:-2]
    usage = ("Try 'target 1 3 times' or 'target 2 60 min' "
             "(the goal number from 'goals'), or 'target 1 off'.")
    if len(words) < 3 or not words[1].isdigit():
        raise UsageError(usage)
    goal_id = _pick_goal(session, int(words[1]))
    if words[2:] == ["off"]:
        removed = db.clear_weekly_target(conn, user_id, goal_id)
        title = db.get_goal(conn, user_id, goal_id)["title"]
        return (f"Removed the weekly target for '{title}'." if removed
                else f"'{title}' didn't have a weekly target.")
    if len(words) != 4 or not words[2].isdigit():
        raise UsageError(usage)
    if words[3] in TIMES_WORDS:
        kind = "times"
    elif words[3] in MIN_WORDS:
        kind = "minutes"
    else:
        raise UsageError(usage)
    target = db.set_weekly_target(conn, user_id, goal_id, kind, int(words[2]))
    done = progress(conn, user_id, target, today)
    return (f"Weekly target set: '{target['title']}', {target_text(target)}. "
            f"So far: {short_progress(target, done)}.")


def _show_goal_tree(session: Session, conn: sqlite3.Connection, user_id: int,
                    n: int, today: str) -> str:
    """2.1 hierarchy: goal > objectives > milestones (progress from tasks) > target."""
    goal = db.get_goal(conn, user_id, _pick_goal(session, n))
    target = db.get_weekly_target(conn, user_id, goal["goal_id"])
    head = f"Goal {n}: {goal['title']}"
    if target:
        head += (f" (weekly target: {target_text(target)}; so far "
                 f"{short_progress(target, progress(conn, user_id, target, today))})")
    lines = [head]
    session.objective_numbers, session.milestone_numbers = {}, {}
    session.tree_shown = True
    objectives = db.get_objectives(conn, user_id, goal["goal_id"])
    for o in objectives:
        on = len(session.objective_numbers) + 1
        session.objective_numbers[on] = o["objective_id"]
        lines.append(f"  Objective {on}: {o['title']}")
        for m in db.get_milestones(conn, user_id, o["objective_id"]):
            mn = len(session.milestone_numbers) + 1
            session.milestone_numbers[mn] = m["milestone_id"]
            done, total = db.milestone_progress(conn, user_id, m["milestone_id"])
            state = ("done" if total and done == total else
                     f"{done} of {plural(total, 'task')} done" if total else "no tasks yet")
            by = f" (by {fmt_day(m['due_date'])})" if m["due_date"] else ""
            lines.append(f"    Milestone {mn}: {m['title']}{by}, {state}")
    if not objectives:
        lines.append(f"  No objectives yet. Add one: 'add objective {n} <title>'.")
    elif not session.milestone_numbers:
        lines.append("  Add a milestone: 'add milestone 1 <title> [by <day>]'.")
    else:
        lines.append("Link a task: 'add task <title> [day] milestone N'.")
    return "\n".join(lines)


def _pick_numbered(numbers: dict[int, int] | None, n: int, kind: str,
                   n_goal_hint: str) -> int:
    if numbers is None:                        # no 'goal N' shown yet in this session
        raise UserError(f"Say '{n_goal_hint}' first, so we're looking at the same list.")
    if n not in numbers:
        raise UserError(f"There's no {kind} {n} in that list. Say '{n_goal_hint}' to see it again.")
    return numbers[n]


def _pick_goal(session: Session, n: int) -> int:
    if not session.goal_numbers:
        raise UserError("Say 'goals' first, so we're looking at the same list.")
    if n not in session.goal_numbers:
        raise UserError(f"There's no goal {n} in the list. Say 'goals' to see it again.")
    return session.goal_numbers[n]


def _added_task_message(conn: sqlite3.Connection, user_id: int, task_id: int) -> str:
    """Repeat back what was understood, read from the database."""
    task = db.get_task(conn, user_id, task_id)
    est = (fmt_minutes(task["estimated_minutes"]) if task["estimated_minutes"]
           else "no time estimate yet")
    msg = f"Added '{task['title']}' for {fmt_day(task['due_date'])} ({est})"
    if task["goal_id"] is not None:
        msg += f", toward '{db.get_goal(conn, user_id, task['goal_id'])['title']}'"
    if task["milestone_id"] is not None:
        msg += f", milestone '{db.get_milestone(conn, user_id, task['milestone_id'])['title']}'"
    if task["deadline"]:
        msg += f", deadline {fmt_day(task['deadline'])}"
    if task["priority"] != "normal":
        msg += f", {task['priority']} priority"
    return msg + ". Say 'tasks' to see your list."


# ---------- The brain ----------

def handle(command: str, session: Session, conn: sqlite3.Connection,
           today: str, llm: LLM | None = None, show_trace: bool = False,
           planning: Callable[[], tuple] | None = None) -> str:
    """llm=None means plain language is off (tests, --offline, no API key).
    planning=None means 'plan tomorrow' uses the deterministic planner; else
    it is a factory for the (Planner, Reviewer, Coach) planning agents."""
    text = command.strip()
    lower = text.lower()
    words = lower.split()

    # Commands that work without anyone signed in
    name = parse_identify(text)
    if name is not None:
        try:
            found = session.switch_user(name)
        except LookupError as e:
            security.log(conn, "unknown_name", None, text)
            return str(e) + _name_suggestion(conn, name)
        uid = session.current_user_id()
        waiting = take_waiting(conn, uid, today)       # 1.1: posted by the scheduler
        if not waiting:
            return f"Hi {found}! Say 'briefing' for today's summary."
        parts = [f"Hi {found}!"]
        if "briefing" in waiting:
            session.task_numbers = number_tasks(open_tasks(conn, uid, today))
            parts.append(build_briefing(conn, uid, found, today))
        if "review" in waiting:
            session.task_numbers = number_tasks(open_tasks(conn, uid, today))
            parts.append(build_review(conn, uid, found, today))
        return "\n\n".join(parts)
    if lower == "help":
        return HELP
    if lower == "bye":
        session.end()
        return "Bye! Session ended."

    # Everything else needs to know who is talking. The user_id comes
    # from the session, never from what was typed.
    try:
        user_id = session.current_user_id()
    except NoActiveUser as e:
        security.log(conn, "no_user", None, text, str(e))
        return str(e)
    user_name = session.user_name or ""

    # A previewed plan only survives until the NEXT command (4.1 / 6.1:
    # the user accepts exactly what they just saw, or nothing is saved).
    pending, session.pending_plan = session.pending_plan, None
    # Same rule for held plain-language changes: 'yes' right now, or never.
    held, session.pending_actions = session.pending_actions, []
    if held and lower in YES_WORDS:
        session.task_numbers = {}          # old numbers may no longer match
        return run_held(session, conn, today, held)
    if held:
        note_skipped(session, said_no=lower in NO_WORDS)
    if held and lower in NO_WORDS:
        return "OK, I didn't make those changes."

    try:
        if lower == "goals":
            return _show_goals(session, conn, user_id)

        if words and words[0] == "calendar":          # M8: read-only calendar
            if len(words) == 3 and words[1] == "import":
                return import_calendar(conn, user_id, text.split()[2], today)
            day = parse_day(words[1], today) if len(words) == 2 else today
            if len(words) > 2 or day is None:
                raise UsageError("Try 'calendar', 'calendar tomorrow' or "
                                 "'calendar import sarah.ics'.")
            return (day_summary(conn, user_id, day)
                    or f"Nothing on your calendar for {fmt_day(day)}.")

        if words and words[0] == "schedule":          # 1.1: each user's times
            if len(words) == 1:
                return schedule_text(db.get_user(conn, user_id))
            if len(words) == 3 and words[1] in ("briefing", "review"):
                user = db.set_schedule(conn, user_id, **{f"{words[1]}_time": words[2]})
                return f"Done. {schedule_text(user)}"
            raise UsageError("Try 'schedule', 'schedule briefing 07:00' or "
                             "'schedule review 21:30'.")

        if words and words[0] == "timezone":
            if len(words) != 2:
                raise UsageError("Try 'timezone Europe/London' or 'timezone America/New_York'.")
            user = db.set_schedule(conn, user_id, timezone=text.split()[1])
            return f"Done. {schedule_text(user)}"

        if len(words) == 2 and words[0] == "goal" and words[1].isdigit():
            return _show_goal_tree(session, conn, user_id, int(words[1]), today)

        if words[:2] == ["add", "objective"]:
            parts = text.split(None, 3)
            if len(parts) < 4 or not parts[2].isdigit():
                raise UsageError("Try 'add objective 1 Strong applications' (1 = the goal "
                                 "number from 'goals').")
            goal_id = _pick_goal(session, int(parts[2]))
            oid = db.add_objective(conn, user_id, goal_id, parts[3])
            o = db.get_objective(conn, user_id, oid)
            return (f"Added objective '{o['title']}' to '{db.get_goal(conn, user_id, goal_id)['title']}'. "
                    f"Say 'goal {parts[2]}' to see it.")

        if words[:2] == ["add", "milestone"]:
            parts = text.split(None, 3)
            if len(parts) < 4 or not parts[2].isdigit():
                raise UsageError("Try 'add milestone 1 CV updated by friday' (1 = the "
                                 "objective number from 'goal N').")
            oid = _pick_numbered(session.objective_numbers if session.tree_shown else None,
                                 int(parts[2]), "objective", "goal N")
            title, due = parts[3], None
            bits = title.rsplit(None, 2)
            if len(bits) == 3 and bits[1].lower() in ("by", "due"):
                due = parse_day(bits[2], today)
                if due is None:
                    raise UsageError(f"I didn't understand the date '{bits[2]}'.")
                title = bits[0]
            mid = db.add_milestone(conn, user_id, oid, title, due)
            m = db.get_milestone(conn, user_id, mid)
            by = f", by {fmt_day(m['due_date'])}" if m["due_date"] else ""
            return f"Added milestone '{m['title']}'{by}."

        if words and words[0] == "target":
            return _set_target(session, conn, user_id, words, today)

        if lower == "week":
            return build_week(conn, user_id, today)

        if words[:2] == ["add", "goal"]:
            title = text.split(None, 2)[2] if len(words) > 2 else ""
            goal_id = db.add_goal(conn, user_id, title)
            goal = db.get_goal(conn, user_id, goal_id)
            return f"Added goal '{goal['title']}'. Say 'goals' to see your goals."

        if words[:2] == ["add", "task"]:
            p = parse_add_task(text.split()[2:], today)
            goal_id = _pick_goal(session, p.goal) if p.goal is not None else None
            mid = (_pick_numbered(session.milestone_numbers if session.tree_shown else None,
                                  p.milestone, "milestone", "goal N")
                   if p.milestone is not None else None)
            if mid is not None:                # a milestone belongs to one goal
                goal_id = db.get_milestone(conn, user_id, mid)["goal_id"]
            task_id = db.add_task(conn, user_id, p.title, p.due_date, p.minutes, goal_id,
                                  priority=p.priority, deadline=p.deadline)
            if mid is not None:
                with conn:
                    conn.execute("UPDATE tasks SET milestone_id = ? WHERE task_id = ? AND "
                                 "user_id = ?", (mid, task_id, user_id))
            return _added_task_message(conn, user_id, task_id)

        if words and words[0] == "priority":
            if len(words) != 3 or words[2] not in db.PRIORITIES:
                raise UsageError("Try 'priority 2 high' (or normal / low).")
            task = db.set_priority(conn, user_id, _pick_task(session, words[1]), words[2])
            return f"'{task['title']}' is now {task['priority']} priority."

        if words and words[0] == "deadline":
            if len(words) != 3:
                raise UsageError("Try 'deadline 2 friday', 'deadline 2 2026-11-30' "
                                "or 'deadline 2 off'.")
            task_id = _pick_task(session, words[1])
            if words[2] == "off":
                task = db.set_deadline(conn, user_id, task_id, None)
                return f"Removed the deadline from '{task['title']}'."
            day = parse_day(words[2], today)
            if day is None:
                raise UserError("Deadline should be 'friday', 'tomorrow' or like 2026-11-30.")
            task = db.set_deadline(conn, user_id, task_id, day)
            return f"'{task['title']}' now has a deadline of {fmt_day(task['deadline'])}."

        if words and words[0] == "cancel":
            if len(words) != 2:
                raise UsageError("Try 'cancel 2' (the number from your 'tasks' list).")
            task = db.cancel_task(conn, user_id, _pick_task(session, words[1]))
            if task["status"] != "cancelled":
                return "Something went wrong: that task was NOT cancelled."
            return f"Cancelled '{task['title']}'. It stays in your history."

        if lower == "briefing":
            session.task_numbers = number_tasks(open_tasks(conn, user_id, today))
            return build_briefing(conn, user_id, user_name, today)

        if words and words[0] in ("tasks", "task"):    # "task" = common slip
            if len(words) == 1:
                return _show_tasks(session, conn, user_id, today)
            day = parse_day(words[1], today) if len(words) == 2 else None
            if day is None:
                raise UsageError("Try 'tasks', 'tasks tomorrow' or 'tasks friday'.")
            return _show_tasks(session, conn, user_id, today, day)

        if lower == "review":
            session.task_numbers = number_tasks(open_tasks(conn, user_id, today))
            return build_review(conn, user_id, user_name, today)

        if words and words[0] == "done":
            if len(words) not in (2, 3):
                raise UsageError("Try 'done 2' or 'done 2 40' (40 = minutes it took).")
            task_id = _pick_task(session, words[1])
            minutes = _parse_minutes(words[2]) if len(words) == 3 else None
            return complete_message(db.complete_task(conn, user_id, task_id, minutes))

        if words and words[0] == "defer":
            if len(words) not in (3, 4):
                raise UsageError("Try 'defer 3 time' or 'defer 3 conflict 2026-11-20'. "
                                f"Reasons: {', '.join(db.USER_DEFER_REASONS)}.")
            task_id = _pick_task(session, words[1])
            reason = words[2]
            if reason not in db.USER_DEFER_REASONS:
                # The command's SHAPE is right ('defer 3 lazy'), only the reason
                # isn't allowed: answer here, never hand it to the model (found in
                # the 27 Nov live demo: the model moved the task with 'other').
                raise UserError(f"Reason should be one of: "
                                f"{', '.join(db.USER_DEFER_REASONS)}. I record "
                                "circumstances, not judgments.")
            new_date = _parse_when(words[3] if len(words) == 4 else None, today)
            task = db.defer_task(conn, user_id, task_id, new_date, reason)
            return defer_message(conn, user_id, task, reason)

        if words and words[0] == "rate":
            parts = text.split(None, 2)
            if len(parts) < 2 or parts[1] not in {"1", "2", "3", "4", "5"}:
                raise UsageError("Try 'rate 4' (1 = rough, 5 = great), "
                                "or add a note: 'rate 3 too many meetings'.")
            already = db.get_daily_review(conn, user_id, today) is not None
            review = db.save_daily_review(conn, user_id, today, int(parts[1]),
                                          parts[2] if len(parts) == 3 else None)
            return rate_message(review, updated=already)

        if lower in ("plan", "plan tomorrow", "plan basic"):
            # 4.1: Tree-of-Thought ONLY here; 'plan basic' = the deterministic planner.
            if planning is not None and lower != "plan basic":
                plan = make_tot_plan(conn, session, today, planning)
            else:
                plan = make_plan(conn, user_id, today)
            session.pending_plan = plan if plan.decisions else None
            return plan_text(plan)

        if lower == "accept":
            if not isinstance(pending, Plan):
                return "There's no plan waiting. Say 'plan tomorrow' first."
            session.task_numbers = {}          # old numbers may no longer match
            if isinstance(pending, TotPlan):
                return accept_tot_plan(conn, user_id, today, pending)
            return accept_plan(conn, user_id, today, pending)

        if lower == "undo":                    # 6.1: every action can be undone
            session.task_numbers = {}          # old numbers may no longer match
            return undo_last(conn, user_id)

        if lower == "history":
            return build_history(conn, user_id)

        if lower in ("carry", "carry yes"):
            reply = carry_forward(conn, user_id, today, confirmed=(lower == "carry yes"))
            session.task_numbers = {}    # old numbers no longer match
            return reply

    except UsageError as e:
        if llm is None:
            security.log(conn, "rejected", user_id, text, str(e))
            return str(e)
        # Not really a command ("done with my run"): plain language below.
    except (UserError, ValueError, LookupError) as e:
        # Logged AFTER the failed action, so the entry survives any rollback.
        # The reply is the same either way: a cross-user attempt looks exactly
        # like "not found" to the user (no hint that the record exists).
        security.log(conn, security.kind_for(e), user_id, text, security.detail_for(e))
        return str(e)

    if llm is not None:
        if security.is_paused(conn, "plain_language"):           # 6.1 pause
            return security.PAUSED_REPLY["plain_language"]
        return _ask_model(text, session, conn, today, llm, show_trace)
    # 6.1: distress / health / money get the support message even with the
    # model OFF (found 27 Nov: offline, "I can't cope" got "didn't understand").
    topic = sensitive_topic(text)
    if topic is not None:
        return SUPPORT[topic]
    security.log(conn, "not_understood", user_id, text)
    return "Sorry, I didn't understand that. Type 'help' for the list of commands."


def _ask_model(text: str, session: Session, conn: sqlite3.Connection, today: str,
               llm: LLM, show_trace: bool) -> str:
    calls = getattr(llm, "calls", None)          # ClaudeLLM keeps a call record
    before = len(calls) if calls is not None else 0
    result = run_turn(text, session, conn, today, llm)
    if result.tool_calls and any(n in r for r in result.trace
                                 for n in ("complete_task", "defer_task", "create_task")):
        session.task_numbers = {}                # a change may shift the numbering
    if not show_trace:
        return result.reply
    lines = ["   " + (t if len(t) < 150 else t[:147] + "...") for t in result.trace]
    if calls is not None:
        new = calls[before:]
        lines.append(f"   [{len(new)} model calls, {sum(c.seconds for c in new):.1f} s, "
                     f"${sum(c.cost_usd for c in new):.4f}]")
    return "\n".join(lines + [result.reply])


def _start_model(offline: bool) -> LLM | None:
    if offline:
        print("Plain language is OFF (--offline). Exact commands work as usual.")
        return None
    try:
        from app.claude_llm import ClaudeLLM     # imported here: --offline needs no SDK
        llm = ClaudeLLM()
    except (LLMError, ImportError) as e:
        print(f"Plain language is OFF ({e}). Exact commands work as usual.")
        return None
    print(f"Plain language is ON ({llm.model}).")
    return llm


def _start_retrieval(conn: sqlite3.Connection) -> None:
    """3.1 retrieval: local embeddings, so it is on even with --offline."""
    try:
        from app.estimates import use_retriever
        from app.retrieval import Retriever
        use_retriever(Retriever(conn))
        print("Retrieval is ON (local, nothing leaves this computer).")
    except Exception as e:                       # e.g. chromadb not installed
        print(f"Retrieval is OFF ({type(e).__name__}); estimates use same-title history.")


def _today_for(conn: sqlite3.Connection, session: Session, command: str) -> str:
    """'Today' in the time zone of whoever is (or is about to be) talking (1.1)."""
    name = parse_identify(command.strip())
    row = db.get_user_by_name(conn, name) if name else None
    uid = row["user_id"] if row else session._user_id
    return user_today(conn, uid) if uid else date.today().isoformat()


def _start_scheduler(db_path: str) -> None:
    """1.1: post each user's briefing / review notice at their time, with no
    prompt typed. Own thread, own database connection; posts names only."""
    import threading
    import time as _time
    from datetime import datetime, timezone

    def loop():
        c = db.connect(db_path)
        while True:
            for notice in due_notices(c, datetime.now(timezone.utc)):
                print(f"\n[{datetime.now().strftime('%H:%M')}] {notice.text}\n> ",
                      end="", flush=True)
            _time.sleep(CHECK_EVERY_SECONDS)

    threading.Thread(target=loop, daemon=True, name="scheduler").start()
    print("Scheduler is ON: briefing and review notices arrive at each person's set time.")


def _start_voice():
    """Milestone 3: offline text-to-speech into .wav files (one folder per session)."""
    try:
        from app.tts import PiperTTS, VoiceOut
        voice = VoiceOut(PiperTTS())
        print("Voice is ON: each reply is also saved as a .wav file (deleted on bye).")
        return voice
    except Exception as e:
        print(f"Voice is OFF ({e}).")
        return None


def _planning_agents() -> Callable[[], tuple] | None:
    """4.1 / 5.1 planning agents (CrewAI on Claude), only with the model ON."""
    try:
        from app.tot_agents import ClaudeCoach, ClaudePlanner, ClaudeReviewer
    except ImportError as e:
        print(f"Planning agents are OFF ({e}); 'plan tomorrow' uses simple rules.")
        return None
    return lambda: (ClaudePlanner(), ClaudeReviewer(), ClaudeCoach())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Goal Assistant")
    parser.add_argument("--offline", action="store_true", help="don't use the model")
    parser.add_argument("--no-retrieval", action="store_true",
                        help="don't load the local embedding model")
    parser.add_argument("--voice", action="store_true",
                        help="also speak each reply into a .wav file (offline Piper voice)")
    parser.add_argument("--trace", action="store_true",
                        help="show the model's tool calls and cost (for the demo)")
    args = parser.parse_args(argv)
    conn = db.connect(str(DB_PATH))
    session = Session(conn)
    print("Goal Assistant. Type 'help' for commands, 'quit' to exit.")
    if not args.no_retrieval:
        _start_retrieval(conn)
    llm = _start_model(args.offline)
    planning = _planning_agents() if llm is not None else None
    voice = _start_voice() if args.voice else None
    _start_scheduler(str(DB_PATH))
    while True:
        try:
            command = input("> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if command.strip().lower() in ("quit", "exit"):
            break
        if planning and command.strip().lower() in ("plan", "plan tomorrow"):
            print("Planning tomorrow with the planning agents (up to a minute)...")
        reply = handle(command, session, conn, _today_for(conn, session, command), llm,
                       args.trace, planning)
        print(reply)
        if voice is not None:
            path = voice.say(reply, session.session_id)
            if path is not None:
                print(f"(spoken: {path.relative_to(path.parents[2])})")
    if voice is not None:
        voice.close()                      # the last session's audio is deleted too
    conn.close()


if __name__ == "__main__":
    main()
