"""One evening planning run, with all state going through the MCP server.

Checkpoint 5.1, "Evening: a small dependency graph":
  1. The Coach brief and the capacity lookup run IN PARALLEL
     (asyncio.gather over MCP calls).
  2. Sequential handoff: the briefs (one way, Coach -> Planner) and the
     capacity go into the planning problem.
  3. The iterative Planner <-> Reviewer beam search (app/tot.py).
  4. Every explored branch is saved through save_branch_state with its
     branch_id and parent_id (4.1).
The best plan goes back to the caller (the Coordinator / CLI). Nothing about
the tasks is written here: that only happens when the user accepts (T4).
"""

import asyncio
import time
import uuid
from dataclasses import dataclass, field

from mcp.shared.memory import create_connected_server_and_client_session

from app import coach as coach_mod
from app.estimates import retriever_for
from app.mcp_state import StateClient, build_server
from app.tot import (AgentError, Budget, PlanningProblem, Planner, Reviewer,
                     SearchResult, search)
from app.tot_state import assemble, rates_from_json, task_from_json


@dataclass
class PlanRun:
    run_id: str
    session_id: str
    problem: PlanningProblem
    result: SearchResult
    briefs: dict
    state_calls: int = 0
    branches_saved: int = 0
    timings: dict = field(default_factory=dict)


async def coach_briefs(state: StateClient, coach: coach_mod.Coach,
                      budget: Budget | None = None) -> tuple[dict, dict, dict]:
    """The Coach's half of step 1: tasks, rates, then a brief per task that
    needs one (its history and strategy lookups also in parallel)."""
    tasks_json, rates_json = await asyncio.gather(state.call("get_tasks"),
                                                  state.call("get_success_rates"))
    tasks = {k: [task_from_json(t) for t in tasks_json[k]]
             for k in ("tasks", "not_planned", "leave")}
    rates = rates_from_json(rates_json["rates"])
    session_id = tasks_json["session_id"]

    async def one(task):
        history = await state.call("get_task_history", task_id=task.task_id)
        pattern = coach_mod.pattern_of([e["reason"] for e in history["events"]
                                        if e["event_type"] == "deferred" and e["reason"]])
        cards, similar = await asyncio.gather(
            state.call("search_context", query=task.title, reason=pattern),
            state.call("search_context", query=task.title, reason=pattern, source="history"))
        return task.task_id, coach_mod.build_brief(task, history, cards["cards"], rates,
                                                   session_id, similar["tasks"])

    briefs = dict(await asyncio.gather(*(one(t) for t in tasks["tasks"]
                                         if coach_mod.needs_brief(t))))
    if briefs and budget is not None and not isinstance(coach, coach_mod.CodeCoach):
        if budget.can_call():
            budget.spend("coach")             # the Coach's one batched call
            try:
                notes = await asyncio.to_thread(coach.notes, list(briefs.values()))
            except AgentError:
                notes = {}                    # the facts are enough; no note
            for tid, note in notes.items():
                briefs[tid]["note"] = note
    return tasks, rates, briefs


async def plan_run_async(conn, session, today: str, planner: Planner, reviewer: Reviewer,
                         coach: coach_mod.Coach | None = None, beam_width: int = 3,
                         budget: Budget | None = None, retriever=None) -> PlanRun:
    coach = coach or coach_mod.CodeCoach()
    budget = budget or Budget()
    budget.start()                    # 4.1: 40 calls / 60 s for the WHOLE run, Coach included
    for agent in (planner, reviewer, coach):
        if hasattr(agent, "budget"):
            agent.budget = budget             # so an agent's retry counts too
    retriever = retriever if retriever is not None else retriever_for(conn)
    server = build_server(conn, session, today, retriever)   # user fixed from the session
    run_id = uuid.uuid4().hex[:12]
    t0 = time.monotonic()
    async with create_connected_server_and_client_session(server._mcp_server) as client:
        state = StateClient(client)
        # 1. Coach brief  ||  capacity lookup
        (tasks, rates, briefs), capacity = await asyncio.gather(
            coach_briefs(state, coach, budget), state.call("get_capacity"))
        t1 = time.monotonic()
        # 2. Sequential handoff into one problem
        problem = assemble(capacity, tasks, rates, briefs)
        # 3. Planner <-> Reviewer beam search (sync; it makes no MCP calls)
        result = await asyncio.to_thread(search, problem, planner, reviewer,
                                         beam_width, budget)
        t2 = time.monotonic()
        # 4. Save every branch (in one call; the server checks each one)
        saved = 0
        if result.tree:
            saved = (await state.call("save_branch_state", run_id=run_id,
                                      branches=result.tree))["saved"]
        t3 = time.monotonic()
    return PlanRun(run_id, capacity["session_id"], problem, result, briefs,
                   state.calls, saved,
                   {"state_seconds": round(t1 - t0 + t3 - t2, 3),
                    "search_seconds": round(t2 - t1, 3),
                    "total_seconds": round(t3 - t0, 3)})


def plan_run(conn, session, today: str, planner: Planner, reviewer: Reviewer,
             coach: coach_mod.Coach | None = None, beam_width: int = 3,
             budget: Budget | None = None, retriever=None) -> PlanRun:
    """The same, for normal (non-async) code like the CLI."""
    return asyncio.run(plan_run_async(conn, session, today, planner, reviewer, coach,
                                      beam_width, budget, retriever))
