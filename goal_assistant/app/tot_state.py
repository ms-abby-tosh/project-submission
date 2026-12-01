"""Builds the Tree-of-Thought PlanningProblem from the database (read only).

Code, not an agent (5.1: "State layer (code, not an agent)"). It takes the
user_id from the caller (the Session), so the search, and later every agent,
only ever sees that one person's tasks. Since Step T2 the agents reach it only through the
MCP state server (app/mcp_state.py).

The same rules as the deterministic planner (app/planner.py) decide the
candidates, their order, realistic minutes and the budget, so the two
planners are compared on exactly the same problem.
"""

import sqlite3
from dataclasses import asdict

from app import db
from app.calendar_data import events_on, free_minutes
from app.guardrails import one_line
from app.estimates import estimate_for
from app.planner import (BUDGET_LIGHTER, BUDGET_NORMAL, LOW_RATING, add_days,
                         candidates, planning_minutes)
from app.tot import MAX_DEPTH, MOVE_MAX_DAYS, PlanningProblem, TaskInfo
from app.weekly import progress


def task_info(conn: sqlite3.Connection, user_id: int, task: sqlite3.Row,
              open_target_goals: set[int]) -> TaskInfo:
    reasons = tuple(e["reason"] for e in db.get_task_history(conn, user_id, task["task_id"])
                    if e["event_type"] == "deferred" and e["reason"])
    return TaskInfo(
        task_id=task["task_id"], title=task["title"], due_date=task["due_date"],
        minutes=planning_minutes(estimate_for(conn, user_id, task)),
        deadline=task["deadline"], priority=task["priority"],
        deferred_count=task["deferred_count"], reasons=reasons,
        goal_id=task["goal_id"], has_target=task["goal_id"] in open_target_goals)


def plan_capacity(conn: sqlite3.Connection, user_id: int, today: str) -> dict:
    """Tomorrow's capacity and budget (lighter after a hard day), as JSON-ready data."""
    plan_date = add_days(today, 1)
    capacity = free_minutes(conn, user_id, plan_date)     # M8: minus calendar time
    review = db.get_daily_review(conn, user_id, today)
    lighter = review is not None and review["rating"] <= LOW_RATING
    budget = int(capacity * (BUDGET_LIGHTER if lighter else BUDGET_NORMAL))
    # M8: free time on the days a task could move to (so moves go to quieter days)
    free_by_day = {add_days(plan_date, k): free_minutes(conn, user_id, add_days(plan_date, k))
                   for k in range(1, MOVE_MAX_DAYS + 1)}
    return {"plan_date": plan_date, "capacity": capacity, "budget": budget,
            "lighter": lighter, "free_by_day": free_by_day,
            "calendar": [{"title": one_line(e["title"], 60), "start": e["start_local"][11:],
                          "end": e["end_local"][11:], "all_day": bool(e["all_day"])}
                         for e in events_on(conn, user_id, plan_date)]}


def plan_tasks(conn: sqlite3.Connection, user_id: int, today: str) -> dict:
    """The tasks to plan (4.1 order, at most MAX_DEPTH), the ones beyond the
    depth limit, and the ones whose deadline already passed (the user decides)."""
    plan_date = add_days(today, 1)
    open_targets = {t["goal_id"] for t in db.get_weekly_targets(conn, user_id)
                    if progress(conn, user_id, t, plan_date) < t["amount"]}
    tasks, leave = [], []
    for row in candidates(conn, user_id, today, plan_date):
        info = task_info(conn, user_id, row, open_targets)
        # Its deadline is before the plan day: moving it would pass it, so
        # (like the deterministic planner) the user decides.
        if info.deadline and info.due_date <= info.deadline < plan_date:
            leave.append(info)
        else:
            tasks.append(info)
    return {"tasks": tasks[:MAX_DEPTH], "not_planned": tasks[MAX_DEPTH:], "leave": leave}


def build_problem(conn: sqlite3.Connection, user_id: int, today: str,
                  success_rates: dict | None = None) -> PlanningProblem:
    return assemble(plan_capacity(conn, user_id, today), plan_tasks(conn, user_id, today),
                    success_rates)


def assemble(capacity: dict, tasks: dict, success_rates: dict | None = None,
             briefs: dict | None = None) -> PlanningProblem:
    return PlanningProblem(plan_date=capacity["plan_date"], capacity=capacity["capacity"],
                           budget=capacity["budget"], tasks=tuple(tasks["tasks"]),
                           not_planned=tuple(tasks["not_planned"]),
                           leave=tuple(tasks["leave"]),
                           success_rates=success_rates or {}, briefs=briefs or {},
                           free_by_day=capacity.get("free_by_day", {}),
                           calendar=tuple(capacity.get("calendar", ())))


# ---------- JSON (MCP sends JSON, not Python objects) ----------

def task_to_json(t: TaskInfo) -> dict:
    return {**asdict(t), "reasons": list(t.reasons)}


def task_from_json(d: dict) -> TaskInfo:
    return TaskInfo(**{**d, "reasons": tuple(d.get("reasons", ()))})


def rates_to_json(rates: dict) -> list[dict]:
    return [{"action": a, "reason": r, "done": d, "shown": n}
            for (a, r), (d, n) in sorted(rates.items())]


def rates_from_json(rows: list[dict]) -> dict:
    return {(r["action"], r["reason"]): (int(r["done"]), int(r["shown"])) for r in rows}
