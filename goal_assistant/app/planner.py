"""Evening planning: propose a plan for tomorrow.  (Checkpoint 4.1)

This is the DETERMINISTIC planner: 4.1's "simple deterministic plan" and
the baseline any later LLM / Tree-of-Thought planner must beat.

It only READS. make_plan() returns a proposal; nothing is written until the
user accepts it (4.1, 6.1). check_plan() runs the 4.1 hard checks.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from app import db
from app.calendar_data import day_summary, free_minutes
from app.briefing import open_tasks
from app.estimates import Estimate, estimate_for
from app.text import fmt_day, fmt_minutes, plural
from app.weekly import amount_text, progress

BUDGET_NORMAL = 0.90         # 4.1: leave a 10-15% buffer
BUDGET_LIGHTER = 0.75        # after a low rating ("we can keep tomorrow lighter")
LOW_RATING = 2
DEADLINE_WINDOW_DAYS = 7     # deadlines within a week count as "deadline tasks"
REPEAT_DEFERRED = 2          # 4.1 order: repeatedly deferred tasks come next
SPLIT_MIN_TASK = 60          # only split tasks of an hour or more...
SPLIT_MIN_PART = 30          # ...and only if BOTH parts are at least 30 minutes
SPLIT_STEP = 15              # split in 15-minute steps
SHRINK_MIN = 15              # a smaller first step is still at least 15 minutes
# (Decided after manual testing: a 1 h + 15 min split left an awkward fragment.)
PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}


def add_days(iso: str, n: int) -> str:
    return (date.fromisoformat(iso) + timedelta(days=n)).isoformat()


@dataclass
class Decision:
    task: sqlite3.Row
    action: str               # keep | bring | split | move | leave, and from the
                              # Tree-of-Thought planner also: shrink | lower | later
    minutes: int              # minutes planned on the plan day (0 for move/leave)
    estimate: Estimate
    planning_minutes: int     # the duration the planner used (may be "your usual")
    later_minutes: int = 0    # split: the part that goes to new_date
    new_date: str | None = None
    why: str = ""             # shown to the user; written by CODE, never by a model


@dataclass
class Plan:
    plan_date: str
    capacity: int
    budget: int
    rating: int | None        # today's rating, if given
    decisions: list[Decision] = field(default_factory=list)
    target_notes: list[str] = field(default_factory=list)
    intro: list[str] = field(default_factory=list)    # e.g. how the plan was made
    calendar: str | None = None                       # M8: the plan day's calendar line
    asks: list[str] = field(default_factory=list)     # 6.1: questions instead of guesses

    @property
    def planned_minutes(self) -> int:
        return sum(d.minutes for d in self.decisions)

    @property
    def lighter(self) -> bool:
        return self.rating is not None and self.rating <= LOW_RATING

    @property
    def over_budget(self) -> bool:
        return self.planned_minutes > self.budget


# ---------- Building the plan ----------

def planning_minutes(est: Estimate) -> int:
    """4.1: 'realistic durations corrected by past actual minutes'."""
    return est.usual if est.usual is not None else est.minutes


def crosses_deadline(task: sqlite3.Row, new_date: str) -> bool:
    """Same rule as db.defer_task: moving it would pass its deadline."""
    return bool(task["deadline"]) and task["due_date"] <= task["deadline"] < new_date


def order_key(task: sqlite3.Row, plan_date: str) -> tuple:
    """4.1 order: deadline tasks (soonest first), then repeatedly deferred,
    then by priority, then oldest first."""
    window_end = add_days(plan_date, DEADLINE_WINDOW_DAYS - 1)
    has_deadline = task["deadline"] is not None and task["deadline"] <= window_end
    return (0 if has_deadline else 1,
            task["deadline"] if has_deadline else "",
            0 if task["deferred_count"] >= REPEAT_DEFERRED else 1,
            PRIORITY_RANK[task["priority"]],
            task["due_date"],
            task["task_id"])


def candidates(conn: sqlite3.Connection, user_id: int, today: str,
               plan_date: str) -> list[sqlite3.Row]:
    """Tomorrow's open tasks, plus today's leftovers and older open tasks."""
    seen: dict[int, sqlite3.Row] = {}
    for t in list(db.get_tasks_for_date(conn, user_id, plan_date)) + open_tasks(conn, user_id, today):
        seen.setdefault(t["task_id"], t)
    return sorted(seen.values(), key=lambda t: order_key(t, plan_date))


def next_free_day(conn: sqlite3.Connection, user_id: int, plan_date: str) -> str:
    """The first day after plan_date with free time on the calendar (M8); the
    next day if none in two weeks (or no calendar)."""
    for k in range(1, 15):
        d = add_days(plan_date, k)
        if free_minutes(conn, user_id, d) > 0:
            return d
    return add_days(plan_date, 1)


def make_plan(conn: sqlite3.Connection, user_id: int, today: str) -> Plan:
    plan_date = add_days(today, 1)
    day_after = next_free_day(conn, user_id, plan_date)   # M8: not a blocked day
    capacity = free_minutes(conn, user_id, plan_date)     # M8: minus calendar time
    review = db.get_daily_review(conn, user_id, today)
    rating = review["rating"] if review else None
    share = BUDGET_LIGHTER if rating is not None and rating <= LOW_RATING else BUDGET_NORMAL
    plan = Plan(plan_date, capacity, int(capacity * share), rating,
                calendar=day_summary(conn, user_id, plan_date))

    for task in candidates(conn, user_id, today, plan_date):
        est = estimate_for(conn, user_id, task)
        need = planning_minutes(est)
        room = plan.budget - plan.planned_minutes
        here = "keep" if task["due_date"] == plan_date else "bring"

        if here == "bring" and crosses_deadline(task, plan_date):
            # Its deadline is today (or earlier): moving it would pass it.
            plan.decisions.append(Decision(task, "leave", 0, est, need))
        elif need <= room:
            plan.decisions.append(Decision(task, here, need, est, need))
        elif crosses_deadline(task, day_after):
            # Hard check: due by tomorrow, so it stays even if the day is full.
            plan.decisions.append(Decision(task, here, need, est, need))
        elif (need >= SPLIT_MIN_TASK
              and (first := room // SPLIT_STEP * SPLIT_STEP) >= SPLIT_MIN_PART
              and need - first >= SPLIT_MIN_PART):
            plan.decisions.append(Decision(task, "split", first, est, need,
                                           later_minutes=need - first, new_date=day_after))
        else:
            plan.decisions.append(Decision(task, "move", 0, est, need, new_date=day_after))

    plan.target_notes = _target_notes(conn, user_id, plan)
    return plan


def _target_notes(conn: sqlite3.Connection, user_id: int, plan: Plan) -> list[str]:
    """Inform only: weekly targets with nothing planned for the plan day."""
    planned_goals = {d.task["goal_id"] for d in plan.decisions if d.minutes > 0}
    notes = []
    for t in db.get_weekly_targets(conn, user_id):
        done = progress(conn, user_id, t, plan.plan_date)
        if done < t["amount"] and t["goal_id"] not in planned_goals:
            to_go = amount_text(t["kind"], t["amount"] - done)
            notes.append(f"{t['title']}: {to_go} to go this week, and nothing planned "
                         f"for {fmt_day(plan.plan_date)}. Want to add something?")
    return notes


# ---------- Hard checks (4.1) - run before anything is saved (6.1) ----------

def check_plan(plan: Plan) -> list[str]:
    """Return a list of problems; an empty list means the plan is safe."""
    problems = []
    for d in plan.decisions:
        t = d.task
        if d.action == "split" and d.minutes + d.later_minutes != d.planning_minutes:
            problems.append(f"split parts of '{t['title']}' don't add up")
        if d.action == "split" and min(d.minutes, d.later_minutes) < SPLIT_MIN_PART:
            problems.append(f"a part of '{t['title']}' is under {SPLIT_MIN_PART} min")
        if d.action in ("bring", "keep") and crosses_deadline(t, plan.plan_date):
            problems.append(f"'{t['title']}' would pass its deadline")
        if d.action in ("split", "move", "lower") and d.new_date and \
                crosses_deadline(t, d.new_date):
            problems.append(f"'{t['title']}' would be moved past its deadline")
        if d.action in ("move", "lower") and (not d.new_date or d.new_date <= plan.plan_date):
            problems.append(f"'{t['title']}' needs a later day")
        if d.action == "shrink" and not SHRINK_MIN <= d.minutes < d.planning_minutes:
            problems.append(f"the first step of '{t['title']}' must be "
                            f"{SHRINK_MIN}+ min and shorter than the task")
        if d.action == "shrink" and crosses_deadline(t, plan.plan_date):
            problems.append(f"'{t['title']}' would pass its deadline")
    if plan.over_budget:
        # Allowed only when the extra comes from tasks due by the plan day.
        forced = sum(d.minutes for d in plan.decisions
                     if crosses_deadline(d.task, add_days(plan.plan_date, 1)))
        if plan.planned_minutes - forced > plan.budget:
            problems.append("over budget without a deadline reason")
    return problems


# ---------- Showing the plan ----------

LABELS = {"keep": "Keep ", "bring": "Bring", "split": "Split", "move": "Move ", "leave": "Leave",
          "shrink": "Start", "lower": "Lower", "later": "Later"}


def _minutes_text(d: Decision) -> str:
    est = d.estimate
    if est.usual is not None:
        return (f"{fmt_minutes(d.planning_minutes)}, your usual; "
                f"you estimated {fmt_minutes(est.minutes)}")
    if est.source == "history":
        return f"about {fmt_minutes(est.minutes)}, from {est.based_on} similar past tasks"
    if est.source == "guess":
        return f"{fmt_minutes(est.minutes)} guess"
    return fmt_minutes(est.minutes)


def _notes(d: Decision, plan: Plan) -> str:
    t, notes = d.task, []
    if t["deadline"]:
        notes.append(f"deadline {fmt_day(t['deadline'])}")
    if t["priority"] != "normal":
        notes.append(f"{t['priority']} priority")
    if t["due_date"] == add_days(plan.plan_date, -1):
        notes.append("from today")
    elif t["due_date"] < plan.plan_date:
        notes.append(f"from {fmt_day(t['due_date'])}")
    if t["deferred_count"]:
        notes.append(f"moved {t['deferred_count']}x")
    return "".join(f" - {n}" for n in notes)


def decision_line(d: Decision, plan: Plan) -> str:
    label, title = LABELS[d.action], d.task["title"]
    if d.action == "split":
        assert d.new_date is not None
        return (f"  {label}  {title}: {fmt_minutes(d.minutes)} tomorrow, "
                f"{fmt_minutes(d.later_minutes)} on {fmt_day(d.new_date)}{_notes(d, plan)}"
                + (f". {d.why}." if d.why else ""))
    why = f". {d.why}." if d.why else ""
    if d.action == "move":
        assert d.new_date is not None
        if d.why:
            return (f"  {label}  {title} ({_minutes_text(d)}) -> {fmt_day(d.new_date)}"
                    f"{_notes(d, plan)}{why}")
        return (f"  {label}  {title} ({_minutes_text(d)}) -> {fmt_day(d.new_date)}, "
                f"the day is full{_notes(d, plan)}")
    if d.action == "lower":
        assert d.new_date is not None
        return (f"  {label}  {title}: lower priority, moved to {fmt_day(d.new_date)}"
                f"{_notes(d, plan)}{why}")
    if d.action == "shrink":
        return (f"  {label}  {title}: a first {fmt_minutes(d.minutes)} step tomorrow "
                f"(the whole task is {fmt_minutes(d.planning_minutes)}){_notes(d, plan)}{why}")
    if d.action == "later":
        return (f"  {label}  {title}: not planned tonight (I plan at most 8 tasks), "
                f"it stays on {fmt_day(d.task['due_date'])}")
    if d.action == "leave":
        return (f"  {label}  {title}{_notes(d, plan)}: its deadline has been reached, "
                "so I left it for you to decide")
    return f"  {label}  {title} ({_minutes_text(d)}){_notes(d, plan)}"


CHANGING = ("bring", "split", "move", "shrink", "lower")


def plan_text(plan: Plan) -> str:
    day = fmt_day(plan.plan_date)
    if not plan.decisions:
        return (f"Nothing to plan for {day}. "
                "Add tasks with 'add task <title> tomorrow'.")
    if plan.capacity:
        share = round(plan.budget / plan.capacity * 100)
        lines = [f"Plan for {day} (budget {fmt_minutes(plan.budget)}: "
                 f"{share}% of your {fmt_minutes(plan.capacity)}, leaving a buffer):"]
    else:                                             # an all-day calendar event
        lines = [f"Plan for {day}: your calendar has no free time that day."]
    if plan.calendar:
        lines.append(plan.calendar)
    lines.extend(plan.intro)
    if plan.lighter:
        lines.append(f"Today was rated {plan.rating}/5, so I planned a lighter day.")
    lines.extend(decision_line(d, plan) for d in plan.decisions)
    lines.append(f"Planned: {fmt_minutes(plan.planned_minutes)} of {fmt_minutes(plan.budget)}.")
    if plan.over_budget:
        lines.append("That's over the budget because of tasks due by tomorrow. "
                     "Would you like to move, shrink or cancel something else?")
    guesses = sum(1 for d in plan.decisions if d.minutes and d.estimate.source == "guess")
    if guesses:
        lines.append(f"Includes {plural(guesses, 'guessed estimate')} of 30 min.")
    lines.extend(plan.target_notes)
    lines.extend(plan.asks)
    if any(d.action in CHANGING for d in plan.decisions):
        lines.append("Nothing is saved yet. Say 'accept' to save this plan, "
                     "or anything else to leave things as they are.")
    else:
        lines.append("Nothing needs to move. Say 'accept' to save this plan, "
                     "or anything else to leave things as they are.")
    return "\n".join(lines)


# ---------- Accepting (step 5c) ----------

def signature(plan: Plan) -> list[tuple]:
    """What the user saw, in a comparable form (for the freshness check)."""
    return [(d.task["task_id"], d.action, d.minutes, d.later_minutes, d.new_date)
            for d in plan.decisions] + [("budget", plan.budget), ("date", plan.plan_date)]


def accept_plan(conn: sqlite3.Connection, user_id: int, today: str,
                previewed: Plan) -> str:
    """Save a previewed plan, safely. Returns the message for the user."""
    fresh = make_plan(conn, user_id, today)
    if signature(fresh) != signature(previewed):
        return ("Things changed since the preview, so I didn't save it. "
                "Here's the updated plan:\n" + plan_text(fresh))
    problems = check_plan(fresh)
    if problems:      # 6.1: hard checks before any write
        return ("I found a problem with this plan, so nothing was saved: "
                + "; ".join(problems) + ".")

    return save_plan(conn, user_id, fresh)


def save_plan(conn: sqlite3.Connection, user_id: int, plan: Plan) -> str:
    """Write a checked plan in ONE transaction and confirm from the read-back.
    Used by both planners (the Tree-of-Thought one since Step T4)."""
    ops = [{"action": d.action, "task_id": d.task["task_id"], "minutes": d.minutes,
            "later_minutes": d.later_minutes, "new_date": d.new_date}
           for d in plan.decisions if d.action != "later"]
    planned = [d for d in plan.decisions if d.minutes > 0]
    moved = [d for d in plan.decisions if d.action in ("move", "lower")]
    splits = [d for d in plan.decisions if d.action == "split"]
    saved = db.apply_plan(conn, user_id, plan.plan_date, ops, {
        "capacity": plan.capacity, "budget": plan.budget,
        "planned_minutes": plan.planned_minutes,
        "rating_used": plan.rating if plan.lighter else None,
        "planned_count": len(planned), "moved_count": len(moved),
        "split_count": len(splits)})

    # Read back: confirm from what the database now says (no false confirmation).
    on_day = {t["task_id"]: t for t in db.get_tasks_for_date(conn, user_id, plan.plan_date)}
    if not all(d.task["task_id"] in on_day for d in planned) or not all(
            on_day[d.task["task_id"]]["estimated_minutes"] == d.minutes
            for d in planned if d.action in ("split", "shrink")):
        return "Something went wrong: the plan was NOT saved correctly."
    msg = (f"Saved your plan for {fmt_day(plan.plan_date)}: "
           f"{plural(saved['planned_count'], 'task')}, "
           f"{fmt_minutes(saved['planned_minutes'])} of {fmt_minutes(saved['budget'])}.")
    if moved or splits:
        dates = {d.new_date for d in moved + splits}
        later = dates.pop() if len(dates) == 1 else None
        bits = []
        if moved:
            bits.append(f"{plural(len(moved), 'task')} moved")
        if splits:
            bits.append(f"the rest of {plural(len(splits), 'split task')}")
        where = f"to {fmt_day(later)}" if later else "to later days"
        msg += f" {' and '.join(bits).capitalize()} {where}."
    left = [d for d in plan.decisions if d.action == "leave"]
    for d in left:
        msg += f"\n'{d.task['title']}' is still waiting for your decision (its deadline was reached)."
    return msg + " Say 'tasks tomorrow' to see it."
