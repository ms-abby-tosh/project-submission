"""'plan tomorrow' with the Tree-of-Thought planner, and 'accept'.  (Step T4)

Checkpoint 4.1, "Updated Architecture and Workflow":
  5. "Best complete plan -> ReAct agent -> user: short summary with reasons."
  6. "User accepts or edits -> app code validates -> writes tasks and
     TaskEvents to SQLite -> next day's briefing and review feed outcomes
     back into history."
and the fallback: "the deterministic planner ... labelled 'basic plan, please
review'".

The search result is turned into the SAME Plan the deterministic planner
makes, so the user sees one familiar format and 'accept' saves it with the
same all-or-nothing code (planner.save_plan / db.apply_plan). Everything the
user reads is written by code from the plan's facts; the agents' notes stay
in the developer log.

On 'accept': the plan's INPUTS are checked again (cheap, no model), so a
change since the preview (a task done, added, moved...) means nothing is
saved; then the 4.1 hard checks; then one transaction; then the read-back;
then each task's intervention_id is logged so success rates can be measured.
"""

import sqlite3
from dataclasses import dataclass, field
from typing import Callable

from app import db, security
from app.estimates import estimate_for
from app.planner import Decision, Plan, check_plan, make_plan, save_plan
from app.planner import _target_notes as target_notes
from app.review import MIXED
from app.session import Session
from app.text import plural
from app.tot import PlanningProblem, latest_reason
from app.tot_state import build_problem

BASIC_LABEL = "This is a basic plan, please review it."     # 4.1 wording

# What the user is told about a change, by deferral pattern (code-written,
# never about motivation: TA feedback on 1.1 and 2.1).
PATTERN_TEXT = {"time": "not enough time", "priority": "other things mattering more",
                "conflict": "scheduling conflicts", "blocked": "waiting on something",
                "unclear": "not being sure where to start"}
ACTION_TEXT = {"split": "so it's split rather than moved again",
               "shrink": "so it starts with a smaller first step",
               "move": "so it goes to another day", "defer": "so it goes to the next day",
               "lower_priority": "so its priority is lowered for now"}


@dataclass
class TotPlan(Plan):
    """A Plan made by the Tree-of-Thought planner (keeps what 'accept' needs)."""
    source: str = "tot"
    run_id: str = ""
    inputs: tuple = ()                       # what the plan was based on (freshness)
    interventions: list = field(default_factory=list)   # (task_id, action, reason, id)


def inputs_of(problem: PlanningProblem) -> tuple:
    """The facts a plan depends on. If any change, the preview is stale."""
    def t(x):
        return (x.task_id, x.due_date, x.minutes, x.deadline, x.priority, x.deferred_count)
    return (problem.plan_date, problem.capacity, problem.budget,
            tuple(map(t, problem.tasks)), tuple(map(t, problem.not_planned)),
            tuple(map(t, problem.leave)))


def why_text(action: str, brief: dict | None) -> str:
    pattern = (brief or {}).get("deferrals", {}).get("pattern")
    if action not in ACTION_TEXT:
        return ""
    if pattern in PATTERN_TEXT:
        return f"It moved before because of {PATTERN_TEXT[pattern]}, {ACTION_TEXT[action]}"
    return "To make room"


def basic_plan(conn: sqlite3.Connection, user_id: int, today: str, why: str) -> Plan:
    plan = make_plan(conn, user_id, today)
    plan.intro = [f"{BASIC_LABEL} (The planning agents weren't able to help: {why}.)"]
    return plan


def to_plan(conn: sqlite3.Connection, user_id: int, today: str, run) -> TotPlan:
    problem, best, stats = run.problem, run.result.best, run.result.stats
    review = db.get_daily_review(conn, user_id, today)
    plan = TotPlan(problem.plan_date, problem.capacity, problem.budget,
                   review["rating"] if review else None, run_id=run.run_id,
                   inputs=inputs_of(problem))
    decided = {d.task.task_id: d for d in best.decisions} if best else {}
    order = list(problem.leave) + list(problem.tasks) + list(problem.not_planned)
    for info in order:
        row = db.get_task(conn, user_id, info.task_id)
        est = estimate_for(conn, user_id, row)
        here = "keep" if row["due_date"] == problem.plan_date else "bring"
        d = decided.get(info.task_id)
        if info in problem.leave:
            plan.decisions.append(Decision(row, "leave", 0, est, info.minutes))
            continue
        if d is None:                                    # beyond the depth limit
            plan.decisions.append(Decision(row, "later", 0, est, info.minutes))
            continue
        o, brief = d.option, problem.briefs.get(info.task_id)
        action = {"schedule": here, "split": "split", "shrink": "shrink", "move": "move",
                  "defer": "move", "lower_priority": "lower"}[o.action]
        plan.decisions.append(Decision(row, action, o.minutes, est, info.minutes,
                                       later_minutes=o.later_minutes, new_date=o.new_date,
                                       why=why_text(o.action, brief)))
        plan.interventions.append((info.task_id, o.action, latest_reason(info),
                                   o.intervention_id or f"plan-{o.action}"))
        if brief and brief.get("ask_user"):              # 6.1: mixed reasons -> ask
            plan.asks.append(f"'{info.title}' has moved {info.deferred_count} times for "
                             f"different reasons. {MIXED}")
    plan.target_notes = target_notes(conn, user_id, plan)
    if stats["model_calls"]:
        plan.intro = [f"I compared {plural(stats['nodes_generated'], 'option')} with the "
                      f"planning agents ({stats['model_calls']} calls, "
                      f"{run.timings['total_seconds']:.0f} s)."]
    elif any(d.action in ("move", "lower", "split", "shrink") for d in plan.decisions):
        plan.intro = ["No real choice was left (deadlines and your calendar fill the day), "
                      "so simple rules placed everything; no planning agent was needed."]
    else:
        plan.intro = ["Everything fits as it is, so no planning agent was needed."]
    if run.result.status == "budget":
        plan.intro.append("The planning time ran out, so the last tasks were "
                          "planned by simple rules.")
    return plan


def make_tot_plan(conn: sqlite3.Connection, session: Session, today: str,
                  agents: Callable[[], tuple]) -> Plan:
    """Run the planning agents; on any failure, the labelled basic plan."""
    from app.tot_agents import total_cost        # imported here: --offline needs no SDK
    from app.tot_mcp import plan_run
    user_id = session.current_user_id()
    if security.is_paused(conn, "planning_agents"):                # 6.1 pause
        return basic_plan(conn, user_id, today, security.PAUSED_REPLY["planning_agents"])
    planner, reviewer, coach = agents()
    try:
        run = plan_run(conn, session, today, planner, reviewer, coach)
    except Exception as e:                       # state server / network / session
        return basic_plan(conn, user_id, today, f"{type(e).__name__}")
    db.log_tot_run(conn, user_id, run.run_id, run.result.status, run.result.stats,
                   run.timings["total_seconds"], total_cost(planner, reviewer, coach))
    if run.result.best is None:
        if not run.problem.tasks and not run.problem.leave and not run.problem.not_planned:
            return make_plan(conn, user_id, today)        # nothing to plan
        return basic_plan(conn, user_id, today, run.result.reason)
    plan = to_plan(conn, user_id, today, run)
    if check_plan(plan):                          # belt and braces: never show a bad plan
        return basic_plan(conn, user_id, today, "its plan failed a check")
    return plan


def accept_tot_plan(conn: sqlite3.Connection, user_id: int, today: str,
                    previewed: TotPlan) -> str:
    fresh = build_problem(conn, user_id, today)
    if inputs_of(fresh) != previewed.inputs:
        return ("Things changed since the preview, so I didn't save it. "
                "Say 'plan tomorrow' for an updated plan.")
    # Reload the rows (they may be stale objects) and run the hard checks again.
    for d in previewed.decisions:
        d.task = db.get_task(conn, user_id, d.task["task_id"])
    problems = check_plan(previewed)
    if problems:
        return ("I found a problem with this plan, so nothing was saved: "
                + "; ".join(problems) + ".")
    msg = save_plan(conn, user_id, previewed)
    if msg.startswith("Saved"):
        for task_id, action, reason, iid in previewed.interventions:
            db.log_intervention(conn, user_id, task_id, previewed.plan_date, action,
                                reason, iid)
    return msg

