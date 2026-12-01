"""Morning briefing: a calm, short summary of the user's day.

All facts come from the database. Tone rule: inform, don't shame.
"""

import sqlite3

from app import db
from app.calendar_data import day_summary, free_minutes
from app.estimates import DEFAULT_GUESS_MINUTES, Estimate, estimate_for
from app.text import fmt_day, fmt_minutes, plural  # noqa: F401  (others import these from here)
from app.weekly import goal_progress_map


# ---- Shared by briefing, 'tasks' and 'review' so numbering always matches ----

def open_tasks(conn: sqlite3.Connection, user_id: int, today: str) -> list[sqlite3.Row]:
    """Today's open tasks first, then open tasks from earlier days."""
    return (list(db.get_tasks_for_date(conn, user_id, today))
            + list(db.get_overdue_tasks(conn, user_id, today)))


def number_tasks(tasks: list[sqlite3.Row]) -> dict[int, int]:
    """{1: task_id, 2: task_id, ...} in display order."""
    return {i: t["task_id"] for i, t in enumerate(tasks, start=1)}


def estimate_text(est: Estimate) -> str:
    """How an estimate is shown, so the user always knows where it came from."""
    if est.source == "history":
        return f"about {fmt_minutes(est.minutes)}, from {est.based_on} similar past tasks"
    if est.source == "guess":
        return f"no estimate, {fmt_minutes(est.minutes)} guess"
    if est.usual is not None:
        return f"{fmt_minutes(est.minutes)}; usually about {fmt_minutes(est.usual)}"
    return fmt_minutes(est.minutes)


def task_line(n: int, task: sqlite3.Row, today: str, est: Estimate) -> str:
    notes = []
    if task["deadline"]:
        notes.append(f"deadline {fmt_day(task['deadline'])}")
    if task["priority"] != "normal":
        notes.append(f"{task['priority']} priority")
    if task["due_date"] < today:
        notes.append(f"from {fmt_day(task['due_date'])}")
    if task["deferred_count"]:
        notes.append(f"carried forward (moved {task['deferred_count']}x)")
    return (f"  {n}. {task['title']} ({estimate_text(est)})"
            + "".join(f" - {x}" for x in notes))


def task_lines(conn: sqlite3.Connection, user_id: int, tasks: list[sqlite3.Row],
               today: str, start: int = 1) -> list[str]:
    return [task_line(i, t, today, estimate_for(conn, user_id, t))
            for i, t in enumerate(tasks, start=start)]


# ---- The briefing ----

def build_briefing(conn: sqlite3.Connection, user_id: int, user_name: str,
                   today: str) -> str:
    tasks = db.get_tasks_for_date(conn, user_id, today)
    overdue = db.get_overdue_tasks(conn, user_id, today)
    goals = db.get_goals(conn, user_id)
    capacity = free_minutes(conn, user_id, today)     # M8: minus calendar time

    lines = [f"Good morning, {user_name}. Here's {fmt_day(today)}."]
    if (cal := day_summary(conn, user_id, today)) is not None:
        lines.append(cal)
    accepted = db.get_daily_plan(conn, user_id, today)
    if accepted:
        lines.append(f"You planned this day last night: "
                     f"{fmt_minutes(accepted['planned_minutes'])} of "
                     f"{fmt_minutes(accepted['budget'])}.")

    if not tasks:
        lines.append("Nothing is scheduled for today.")
    else:
        estimates = [estimate_for(conn, user_id, t) for t in tasks]
        # Same realistic duration as the planner (4.1): "your usual" when your
        # estimate is far off. Each line still shows your own number too.
        total = sum(e.usual if e.usual is not None else e.minutes for e in estimates)
        lines.append(f"You have {plural(len(tasks), 'task')} today "
                     f"(about {fmt_minutes(total)} of {fmt_minutes(capacity)} available):")
        lines.extend(task_lines(conn, user_id, tasks, today))

        guesses = sum(1 for e in estimates if e.source == "guess")
        if guesses == 1:
            lines.append(f"1 task has no estimate, so I counted "
                         f"{DEFAULT_GUESS_MINUTES} min as a guess.")
        elif guesses > 1:
            lines.append(f"{guesses} tasks have no estimate, so I counted "
                         f"{DEFAULT_GUESS_MINUTES} min each as a guess.")
        if total > capacity:
            lines.append(f"Heads-up: that's about {fmt_minutes(total - capacity)} more "
                         "than your available time. We could move or shrink a task "
                         "if you'd like.")

    if overdue:
        lines.append("From earlier days, still open "
                     "(we can sort these out at this evening's review):")
        lines.extend(task_lines(conn, user_id, overdue, today, start=len(tasks) + 1))

    if goals:
        weekly = goal_progress_map(conn, user_id, today)
        lines.append("Working toward: " + ", ".join(
            g["title"] + (f" ({weekly[g['goal_id']]})" if g["goal_id"] in weekly else "")
            for g in goals) + ".")

    return "\n".join(lines)
