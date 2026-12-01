"""Turning typed words into values.

Strict on purpose: it only understands a few fixed patterns. Free-form
language is the LLM's job in Milestone 4; this code will still validate
whatever the LLM produces.
"""

import re
from datetime import date, timedelta
from typing import NamedTuple

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday",
            "saturday", "sunday"]
MINUTES_RE = re.compile(r"^(\d+)(m|min|mins|minutes)$")   # "45m", "45min"
MINUTE_WORDS = {"m", "min", "mins", "minutes"}            # "45 min"
MAX_TASK_MINUTES = 24 * 60


PRIORITY_WORDS = ("high", "normal", "low")
DEADLINE_WORDS = ("by", "due")


class ParsedTask(NamedTuple):
    title: str
    due_date: str
    minutes: int | None
    goal: int | None
    deadline: str | None
    priority: str
    milestone: int | None = None      # 2.1 hierarchy: the milestone number from 'goal N'


class ParseError(ValueError):
    """What was typed couldn't be understood. The message is shown to the user."""


def parse_day(word: str, today: str) -> str | None:
    """'today' / 'tomorrow' / 'friday' / 'next week' / 'in a week' / '2026-11-20'
    -> 'YYYY-MM-DD'.
    Returns None if the word isn't a date."""
    w = word.lower()
    t = date.fromisoformat(today)
    if w == "today":
        return today
    if w == "tomorrow":
        return (t + timedelta(days=1)).isoformat()
    if w == "next week":                           # the Monday of next week
        return (t + timedelta(days=7 - t.weekday())).isoformat()
    if w == "in a week":
        return (t + timedelta(days=7)).isoformat()
    if w in WEEKDAYS:
        # the NEXT such day; saying today's weekday means one week ahead
        days_ahead = (WEEKDAYS.index(w) - t.weekday()) % 7 or 7
        return (t + timedelta(days=days_ahead)).isoformat()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", w):
        try:
            return date.fromisoformat(w).isoformat()
        except ValueError:
            raise ParseError(f"'{word}' isn't a real date.")
    return None


def parse_add_task(words: list[str], today: str) -> ParsedTask:
    """Read 'add task' words. Options are taken from the END, in any order:
         a date, minutes ('45m' / '45 min'), 'goal N', 'milestone N',
         a deadline ('by friday' / 'due 2026-11-30'), 'priority high'.
    Whatever is left is the title."""
    tokens = list(words)
    due = minutes = goal = deadline = priority = milestone = None

    found = True
    while found and tokens:
        found = False
        last = tokens[-1].lower()
        before = tokens[-2].lower() if len(tokens) >= 2 else ""

        if priority is None and before == "priority" and last in PRIORITY_WORDS:
            priority = last
            del tokens[-2:]
            found = True
        elif (deadline is None and before in DEADLINE_WORDS
              and (day := parse_day(last, today)) is not None):
            deadline = day
            del tokens[-2:]
            found = True
        elif goal is None and before == "goal" and last.isdigit():
            goal = int(last)
            del tokens[-2:]
            found = True
        elif milestone is None and before == "milestone" and last.isdigit():
            milestone = int(last)
            del tokens[-2:]
            found = True
        elif minutes is None and (match := MINUTES_RE.match(last)):
            minutes = int(match.group(1))
            tokens.pop()
            found = True
        elif minutes is None and last in MINUTE_WORDS and before.isdigit():
            minutes = int(before)
            del tokens[-2:]
            found = True
        elif due is None and (day := parse_day(last, today)) is not None:
            due = day
            tokens.pop()
            found = True

    title = " ".join(tokens).strip()
    if not title:
        raise ParseError("What's the task? For example: 'add task Write report tomorrow 45m'.")
    if minutes is not None and not 0 < minutes <= MAX_TASK_MINUTES:
        raise ParseError("Minutes should be between 1 and 1440 (24 hours).")
    due = due or today
    if due < today:
        raise ParseError("That date has already passed.")
    if deadline is not None and deadline < due:
        raise ParseError("The deadline is before the day the task is planned for.")
    return ParsedTask(title, due, minutes, goal, deadline, priority or "normal", milestone)
