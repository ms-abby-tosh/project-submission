"""Weekly targets: progress is COUNTED from completed tasks, never stored.

Tone rule: state facts ("2 to go, 5 days left"), never judge.
"""

import sqlite3
from datetime import date, timedelta

from app import db
from app.text import fmt_day, fmt_minutes, plural


def week_bounds(today: str) -> tuple[str, str]:
    """Monday and Sunday of the week containing today."""
    t = date.fromisoformat(today)
    monday = t - timedelta(days=t.weekday())
    return monday.isoformat(), (monday + timedelta(days=6)).isoformat()


def days_left(today: str) -> int:
    """Days left in the week, counting today (Sunday = 1)."""
    return 7 - date.fromisoformat(today).weekday()


def progress(conn: sqlite3.Connection, user_id: int, target: sqlite3.Row,
             today: str) -> int:
    start, end = week_bounds(today)
    count, minutes = db.get_goal_progress(conn, user_id, target["goal_id"], start, end)
    return count if target["kind"] == "times" else minutes


def amount_text(kind: str, n: int) -> str:
    return plural(n, "time") if kind == "times" else fmt_minutes(n)


def target_text(target: sqlite3.Row) -> str:
    """'3 times a week' / '1 h a week'."""
    return f"{amount_text(target['kind'], target['amount'])} a week"


def short_progress(target: sqlite3.Row, done: int) -> str:
    """'1 of 3 times this week' / '20 min of 1 h this week'."""
    if target["kind"] == "times":
        return f"{done} of {plural(target['amount'], 'time')} this week"
    return f"{fmt_minutes(done)} of {fmt_minutes(target['amount'])} this week"


def progress_line(target: sqlite3.Row, done: int, today: str) -> str:
    line = f"  {target['title']}: {short_progress(target, done)}"
    if done >= target["amount"]:
        return line + " - target reached"
    to_go = amount_text(target["kind"], target["amount"] - done)
    left = days_left(today)
    return line + f" ({to_go} to go, {plural(left, 'day')} left including today)"


def build_week(conn: sqlite3.Connection, user_id: int, today: str) -> str:
    targets = db.get_weekly_targets(conn, user_id)
    if not targets:
        return ("No weekly targets yet. Set one with 'target <goal N> <amount> times' "
                "or 'target <goal N> <minutes> min', e.g. 'target 1 3 times'.")
    start, end = week_bounds(today)
    lines = [f"This week ({fmt_day(start)} to {fmt_day(end)}):"]
    for t in targets:
        lines.append(progress_line(t, progress(conn, user_id, t, today), today))
    return "\n".join(lines)


def goal_progress_map(conn: sqlite3.Connection, user_id: int,
                      today: str) -> dict[int, str]:
    """{goal_id: '1 of 3 times this week'} for goals that have a target."""
    return {t["goal_id"]: short_progress(t, progress(conn, user_id, t, today))
            for t in db.get_weekly_targets(conn, user_id)}
