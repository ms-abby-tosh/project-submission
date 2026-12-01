"""Tree-of-Thought evening planner (Checkpoint 4.1, roles from 5.1).

Used ONLY for "plan tomorrow" (4.1: "ToT is used only inside the
plan_tomorrow step"). Everything else stays on the simple ReAct agent.

The words from 4.1, and where they are here:
  Thought  = one decision for one task (an Option): schedule, split, shrink,
             move, lower_priority or defer.
  Node     = a partial plan: the decisions so far (a Node).
  Branch   = one alternative decision for the next task (a child Node).
  Depth    = one level per task, in 4.1 order (deadline tasks first, then
             repeatedly deferred, then by priority); at most 8 tasks.
  Branching factor 3; beam search with width 3.
  Evaluation: hard checks in CODE first (prune at once), then the weighted
             rubric: deadline 30, capacity 25, deferral-reason fit 20,
             weekly progress 15, low disruption 10. Deadline, capacity and
             disruption are scored by code; reason fit and progress by the
             Reviewer agent. Below 5.0/10 is pruned; ties (within 0.3) go to
             more buffer, then fewer changes.
  Budget:    at most 40 model calls and 60 seconds; when it runs out, the best
             plan so far is completed by code.
  Failure:   no branch survives, or an agent fails -> the deterministic
             planner (app/planner.py), labelled "basic plan, please review".

The CONTROLLER is a LangChain pipeline (expand | check | review | select),
run once per depth; the loop and every limit live in code, not in a prompt.
The Planner and Reviewer are interfaces: scripted fakes in tests, CrewAI
agents in the app (Step T3). Nothing here touches the database: the search
works on a PlanningProblem built by code from the session user's data only.
"""

import functools
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Callable, Protocol

from langchain_core.runnables import RunnableLambda

ACTIONS = ("schedule", "split", "shrink", "move", "lower_priority", "defer")
CHANGES = {"split", "shrink", "move", "lower_priority", "defer"}   # vs "schedule"

MAX_DEPTH = 8            # 4.1 depth limit; extra tasks are "not planned tonight"
BRANCHING = 3            # 4.1: 3 candidate decisions per task
BEAM_WIDTH = 3           # 4.1: beam search, width 3
PRUNE_BELOW = 5.0        # 4.1: branches scoring below 5.0/10 are dropped
TIE = 0.3                # 4.1: ties within 0.3 points
MAX_CALLS = 40           # 4.1: at most 40 LLM calls per planning session
MAX_SECONDS = 60.0       # 4.1: and 60 seconds
WEIGHTS = {"deadline": 0.30, "capacity": 0.25, "reason_fit": 0.20,
           "progress": 0.15, "disruption": 0.10}               # 4.1 rubric
BUFFER_LOW, BUFFER_HIGH = 0.10, 0.15                            # 4.1: 10-15% buffer
SPLIT_MIN_TASK, SPLIT_MIN_PART = 60, 30      # same rule as the deterministic planner
SHRINK_MIN = 15                              # a shrunk task still needs 15 minutes
MOVE_MAX_DAYS = 14                           # moves stay within two weeks
DEADLINE_WINDOW_DAYS = 7
NEUTRAL = 7.0            # reviewer-style score for "obvious" tasks no agent looked at
MIN_OUTCOMES = 3         # 4.1: new interventions stay neutral until there's data


def add_days(iso: str, n: int) -> str:
    return (date.fromisoformat(iso) + timedelta(days=n)).isoformat()


# ---------- The problem (built by code from ONE user's data) ----------

@dataclass(frozen=True)
class TaskInfo:
    task_id: int
    title: str
    due_date: str
    minutes: int                    # realistic minutes (4.1: corrected by past actuals)
    deadline: str | None
    priority: str
    deferred_count: int
    reasons: tuple[str, ...] = ()   # why it was deferred before, oldest first
    goal_id: int | None = None
    has_target: bool = False        # its goal has a weekly target still to reach


@dataclass(frozen=True)
class PlanningProblem:
    plan_date: str
    capacity: int
    budget: int                     # capacity minus the buffer (planner.py rules)
    tasks: tuple[TaskInfo, ...]     # in 4.1 order, at most MAX_DEPTH
    not_planned: tuple[TaskInfo, ...] = ()   # beyond the depth limit
    leave: tuple[TaskInfo, ...] = ()         # deadline already reached: the user decides
    briefs: dict = field(default_factory=dict)          # task_id -> Coach brief (T2)
    success_rates: dict = field(default_factory=dict)   # (action, reason) -> (done, shown)
    free_by_day: dict = field(default_factory=dict)     # M8: date -> free minutes (calendar)
    calendar: tuple = ()                                 # M8: the plan day's events


# ---------- Thoughts and nodes ----------

@dataclass(frozen=True)
class Option:
    """One thought: a decision for one task."""
    action: str
    minutes: int = 0                # minutes on the plan day
    later_minutes: int = 0          # split: the rest
    new_date: str | None = None     # split / move / lower_priority / defer
    note: str = ""                  # the Planner's one-line reason
    intervention_id: str = ""       # 4.1: logged so outcomes can be measured


@dataclass(frozen=True)
class Decision:
    task: TaskInfo
    option: Option
    reason_fit: float               # 0-10, from the Reviewer (or NEUTRAL)
    progress: float                 # 0-10, from the Reviewer (or NEUTRAL)
    review_note: str = ""


@dataclass(frozen=True)
class Node:
    decisions: tuple[Decision, ...] = ()
    node_id: int = 0
    parent_id: int | None = None
    score: float = 0.0
    parts: tuple = ()               # (("deadline", 9.0), ...) for explaining the score

    @property
    def planned(self) -> int:
        return sum(d.option.minutes for d in self.decisions)

    @property
    def changes(self) -> int:
        return sum(d.option.action in CHANGES for d in self.decisions)


def buffer_minutes(problem: PlanningProblem, node: Node) -> int:
    return problem.capacity - node.planned


# ---------- Hard checks (code; any failure prunes the branch) ----------

def crosses_deadline(task: TaskInfo, new_date: str) -> bool:
    """Same rule as db.defer_task: moving it would pass its deadline."""
    return bool(task.deadline) and task.due_date <= task.deadline < new_date


def quietest_day(problem: "PlanningProblem", task: "TaskInfo", first: int = 2,
                 last: int = 7) -> str:
    """M8: the day (first..last days after the plan day) with the most free
    calendar time that doesn't pass the task's deadline; earliest on ties.
    Without a calendar every day is equal, so this is plan day + first."""
    p = problem.plan_date
    days = [add_days(p, k) for k in range(first, last + 1)]
    ok = [d for d in days if not crosses_deadline(task, d)] or days[:1]
    return max(ok, key=lambda d: (problem.free_by_day.get(d, 0), -days.index(d)))


def must_be_done_on_plan_day(task: TaskInfo, plan_date: str) -> bool:
    return bool(task.deadline) and task.deadline <= plan_date


def hard_check(problem: PlanningProblem, node: Node, task: TaskInfo,
               o: Option) -> str | None:
    """None if the option is allowed, else the reason it isn't."""
    p = problem.plan_date
    if o.action not in ACTIONS:
        return f"unknown action {o.action!r}"
    if o.action == "schedule" and o.minutes != task.minutes:
        return "schedule must plan the whole task"
    if o.action == "split":
        if task.minutes < SPLIT_MIN_TASK:
            return f"only tasks of {SPLIT_MIN_TASK}+ min can be split"
        if o.minutes + o.later_minutes != task.minutes:
            return "split parts don't add up"
        if min(o.minutes, o.later_minutes) < SPLIT_MIN_PART:
            return f"a split part is under {SPLIT_MIN_PART} min"
    if o.action == "shrink" and not SHRINK_MIN <= o.minutes < task.minutes:
        return f"a shrunk task needs {SHRINK_MIN}+ min and less than the original"
    if o.action in ("move", "lower_priority", "defer") and o.minutes != 0:
        return f"{o.action} plans nothing on the plan day"
    if o.action in ("split", "move", "lower_priority", "defer"):
        if not o.new_date or not p < o.new_date <= add_days(p, MOVE_MAX_DAYS):
            return "the new date must be after the plan day, within two weeks"
        if crosses_deadline(task, o.new_date):
            return f"'{task.title}' would pass its deadline"
        if o.action == "defer" and o.new_date != add_days(p, 1):
            return "defer means the next day (use move for another day)"
        if problem.free_by_day.get(o.new_date, 1) == 0:      # M8 capacity check
            return "that day is fully blocked on the calendar"
    forced = must_be_done_on_plan_day(task, p)
    # Only options that ADD minutes can break the budget (found by the T5 stress
    # test: when deadline tasks alone overfill the day, a defer must still pass).
    if o.minutes > 0 and node.planned + o.minutes > problem.budget and not forced:
        return "over the day's budget"
    return None


# ---------- The rubric (code parts) ----------

def deadline_score(problem: PlanningProblem, node: Node) -> float:
    window = add_days(problem.plan_date, DEADLINE_WINDOW_DAYS - 1)
    scores = []
    for d in node.decisions:
        if d.task.deadline and d.task.deadline <= window:
            scores.append({"schedule": 10.0, "split": 8.0, "shrink": 7.0}.get(
                d.option.action, 4.0))      # moved but still before its deadline
    return sum(scores) / len(scores) if scores else 10.0


def capacity_score(problem: PlanningProblem, node: Node) -> float:
    """10 when 85-90% of capacity is used (a 10-15% buffer)."""
    used = node.planned / problem.capacity if problem.capacity else 1.0
    if used > 1.0:
        return 0.0
    if used > 1 - BUFFER_LOW:
        return round(10 * (1 - used) / BUFFER_LOW, 2)
    if used >= 1 - BUFFER_HIGH:
        return 10.0
    return round(max(3.0, 10 - (1 - BUFFER_HIGH - used) * 8), 2)


def disruption_score(node: Node) -> float:
    if not node.decisions:
        return 10.0
    return round(10 * (1 - node.changes / len(node.decisions)), 2)


def latest_reason(task: TaskInfo) -> str:
    """The key success rates are kept under: the latest deferral reason."""
    return task.reasons[-1] if task.reasons else "none"


def adjusted_fit(problem: PlanningProblem, task: TaskInfo, option: Option,
                 fit: float) -> float:
    """4.1 mitigation: weight the critic's score by the intervention's measured
    success rate for this kind of deferral. Neutral until MIN_OUTCOMES."""
    done, shown = problem.success_rates.get((option.action, latest_reason(task)), (0, 0))
    if shown < MIN_OUTCOMES:
        return fit
    return round(0.5 * fit + 0.5 * 10 * done / shown, 2)


def score_node(problem: PlanningProblem, node: Node) -> Node:
    if not node.decisions:
        return node
    parts = {
        "deadline": deadline_score(problem, node),
        "capacity": capacity_score(problem, node),
        "reason_fit": sum(d.reason_fit for d in node.decisions) / len(node.decisions),
        "progress": sum(d.progress for d in node.decisions) / len(node.decisions),
        "disruption": disruption_score(node),
    }
    total = round(sum(WEIGHTS[k] * v for k, v in parts.items()), 2)
    return replace(node, score=total, parts=tuple((k, round(v, 2)) for k, v in parts.items()))


def ranking(problem: PlanningProblem) -> Callable:
    """4.1 order: higher score; within TIE points, more buffer, then fewer changes."""
    def compare(a: Node, b: Node) -> int:
        if abs(a.score - b.score) > TIE:
            return -1 if a.score > b.score else 1
        ka = (buffer_minutes(problem, a), -a.changes, a.score)
        kb = (buffer_minutes(problem, b), -b.changes, b.score)
        return -1 if ka > kb else (1 if ka < kb else 0)
    return functools.cmp_to_key(compare)


# ---------- The agents (interfaces) ----------

class AgentError(Exception):
    """An agent failed even after one retry (5.1): use the fallback plan."""


class Planner(Protocol):
    def propose(self, problem: PlanningProblem, node: Node,
                task: TaskInfo) -> list[Option]: ...


class Reviewer(Protocol):
    def score(self, problem: PlanningProblem, task: TaskInfo,
              candidates: list[tuple[Node, Option]]) -> list[dict]: ...
    # one dict per candidate: {"reason_fit": 0-10, "progress": 0-10, "note": str}


def is_obvious(problem: PlanningProblem, node: Node, task: TaskInfo) -> bool:
    """No real choice to make, so no model call (saves budget, 4.1 feedback):
    it fits with room to spare, was never deferred, and has no deadline."""
    room = problem.budget - node.planned
    return task.deferred_count == 0 and not task.deadline and task.minutes <= room


def code_options(problem: PlanningProblem, node: Node, task: TaskInfo) -> list[Option]:
    """Options worked out by code alone (used when no agent call is needed)."""
    p = problem.plan_date
    if must_be_done_on_plan_day(task, p):
        return [Option("schedule", task.minutes, note="due by the plan day",
                       intervention_id="plan-schedule")]
    if task.minutes <= problem.budget - node.planned:
        return [Option("schedule", task.minutes, intervention_id="plan-schedule")]
    nxt = add_days(p, 1)
    if problem.free_by_day and problem.free_by_day.get(nxt, 1) == 0:
        # M8: the next day is blocked on the calendar: the first day with free time
        free = [d for d in sorted(problem.free_by_day) if problem.free_by_day[d] > 0
                and not crosses_deadline(task, d)]
        if free:
            return [Option("move", new_date=free[0], note="the next day is blocked",
                           intervention_id="plan-move")]
    return [Option("defer", new_date=nxt, note="the day is full",
                   intervention_id="plan-defer")]


# ---------- Budget ----------

@dataclass
class Budget:
    max_calls: int = MAX_CALLS
    max_seconds: float = MAX_SECONDS
    clock: Callable[[], float] = time.monotonic
    calls: int = 0
    planner_calls: int = 0
    reviewer_calls: int = 0
    started: float | None = None

    coach_calls: int = 0

    def start(self) -> None:
        if self.started is None:        # a run may start the clock before the search
            self.started = self.clock()

    @property
    def seconds(self) -> float:
        if self.started is None:        # not started yet: no time used
            return 0.0
        return round(self.clock() - self.started, 2)

    def can_call(self, n: int = 1) -> bool:
        return self.calls + n <= self.max_calls and self.seconds < self.max_seconds

    def spend(self, kind: str) -> None:
        self.calls += 1
        if kind == "planner":
            self.planner_calls += 1
        elif kind == "coach":
            self.coach_calls += 1
        else:
            self.reviewer_calls += 1


# ---------- The result ----------

@dataclass
class SearchResult:
    status: str                     # "ok" | "budget" | "fallback"
    best: Node | None
    reason: str = ""                # why it fell back or stopped early
    stats: dict = field(default_factory=dict)
    beam_history: list = field(default_factory=list)   # [(depth, [scores])] for the demo
    tree: list = field(default_factory=list)   # every branch explored (saved via MCP)


class _Stop(Exception):
    """Raised inside the pipeline when the budget runs out mid-depth."""


# ---------- The controller: a LangChain pipeline per depth ----------

def _expand(planner: Planner, budget: Budget):
    def run(s: dict) -> dict:
        problem, task = s["problem"], s["task"]
        by_code, ask = {}, []
        for i, node in enumerate(s["beam"]):
            if is_obvious(problem, node, task) or must_be_done_on_plan_day(task, problem.plan_date):
                by_code[i] = code_options(problem, node, task)
            else:
                ask.append(i)
        if ask and not budget.can_call(len(ask)):
            raise _Stop("budget")
        for _ in ask:
            budget.spend("planner")
        nodes = s["beam"]
        if getattr(planner, "parallel", False) and len(ask) > 1:
            # Real agents: the beam's Planner calls run at the same time (latency);
            # results are put back in beam order, so the search stays the same.
            with ThreadPoolExecutor(max_workers=len(ask)) as pool:
                got = list(pool.map(lambda i: planner.propose(problem, nodes[i], task), ask))
        else:
            got = [planner.propose(problem, nodes[i], task) for i in ask]
        from_model = dict(zip(ask, got))
        cands = []
        for i, node in enumerate(nodes):
            if i in by_code:
                cands += [(node, o, False) for o in by_code[i]]
            else:
                cands += [(node, o, True) for o in from_model[i][:BRANCHING]]
        s["generated"] += len(cands)
        return {**s, "candidates": cands}
    return run


def _check(s: dict) -> dict:
    kept = []
    for node, option, reviewed in s["candidates"]:
        if hard_check(s["problem"], node, s["task"], option) is None:
            kept.append((node, option, reviewed))
        else:
            s["pruned_hard"] += 1
    return {**s, "candidates": kept}


def _review(reviewer: Reviewer, budget: Budget):
    def run(s: dict) -> dict:
        problem, task = s["problem"], s["task"]
        positions = [i for i, (_, _, reviewed) in enumerate(s["candidates"]) if reviewed]
        scores: dict[int, dict] = {}
        if positions:
            if not budget.can_call():
                raise _Stop("budget")
            budget.spend("reviewer")                  # ONE batched call per depth
            to_review = [s["candidates"][i][:2] for i in positions]
            results = reviewer.score(problem, task, to_review)
            if len(results) != len(to_review):
                raise AgentError("the Reviewer scored the wrong number of options")
            scores = dict(zip(positions, results))
        scored = []
        for i, (node, option, reviewed) in enumerate(s["candidates"]):
            r = scores.get(i)
            fit = float(r["reason_fit"]) if r else NEUTRAL
            prog = float(r["progress"]) if r else (NEUTRAL + (2 if task.has_target and
                                                              option.minutes else 0))
            fit = adjusted_fit(problem, task, option, max(0.0, min(10.0, fit)))
            scored.append((node, option, fit, max(0.0, min(10.0, prog)),
                           r.get("note", "") if r else ""))
        return {**s, "scored": scored}
    return run


def _select(s: dict) -> dict:
    problem = s["problem"]
    children = []
    for node, option, fit, prog, note in s["scored"]:
        s["next_id"] += 1
        child = Node(node.decisions + (Decision(s["task"], option, fit, prog, note),),
                     node_id=s["next_id"], parent_id=node.node_id)
        children.append(score_node(problem, child))
    survivors = [c for c in children if c.score >= PRUNE_BELOW]
    s["pruned_score"] += len(children) - len(survivors)
    survivors.sort(key=ranking(problem))
    beam = survivors[:s["beam_width"]]
    kept = {c.node_id for c in beam}
    for c in children:      # 4.1: every branch with its branch_id and parent_id
        d = c.decisions[-1]
        s.setdefault("tree", []).append({"branch_id": c.node_id, "parent_id": c.parent_id or None,
                          "depth": len(c.decisions), "task_id": d.task.task_id,
                          "action": d.option.action, "minutes": d.option.minutes,
                          "score": c.score, "kept": c.node_id in kept})
    return {**s, "beam": beam}


def complete_by_code(problem: PlanningProblem, node: Node, start: int) -> Node:
    """Finish a partial plan without the model (budget ran out, or capacity
    is used up: 4.1 'remaining tasks are deferred with reason capacity')."""
    for task in problem.tasks[start:]:
        option = code_options(problem, node, task)[0]
        if hard_check(problem, node, task, option) is not None:
            # e.g. deferring would pass its deadline: it has to stay on the day.
            option = Option("schedule", task.minutes, note="can't move it past its deadline",
                            intervention_id="plan-schedule")
        node = score_node(problem, Node(
            node.decisions + (Decision(task, option, NEUTRAL, NEUTRAL, "completed by code"),),
            node_id=node.node_id, parent_id=node.parent_id))
    return node


def search(problem: PlanningProblem, planner: Planner, reviewer: Reviewer,
           beam_width: int = BEAM_WIDTH, budget: Budget | None = None) -> SearchResult:
    budget = budget or Budget()
    budget.start()
    depth_step = (RunnableLambda(_expand(planner, budget)) | RunnableLambda(_check)
                  | RunnableLambda(_review(reviewer, budget)) | RunnableLambda(_select))
    state = {"problem": problem, "beam": [Node()], "beam_width": beam_width,
             "generated": 0, "pruned_hard": 0, "pruned_score": 0, "next_id": 0,
             "tree": []}
    history, status, reason = [], "ok", ""

    def stats() -> dict:
        return {"model_calls": budget.calls, "planner_calls": budget.planner_calls,
                "reviewer_calls": budget.reviewer_calls, "coach_calls": budget.coach_calls, "seconds": budget.seconds,
                "nodes_generated": state["generated"], "pruned_hard": state["pruned_hard"],
                "pruned_score": state["pruned_score"], "depth_reached": len(history),
                "beam_width": beam_width}

    for depth, task in enumerate(problem.tasks):
        best_so_far = state["beam"][0]
        if problem.budget - best_so_far.planned <= 0:
            # Capacity hit zero: the rest is deferred by code (4.1 termination).
            best = complete_by_code(problem, best_so_far, depth)
            return SearchResult("ok", best, "capacity used up", stats(), history, state["tree"])
        try:
            state = depth_step.invoke({**state, "task": task})
        except _Stop:
            best = complete_by_code(problem, best_so_far, depth)
            return SearchResult("budget", best, "the 40-call / 60-second budget ran out",
                                stats(), history, state["tree"])
        except AgentError as e:
            return SearchResult("fallback", None, f"an agent failed: {e}", stats(), history, state["tree"])
        if not state["beam"]:
            return SearchResult("fallback", None,
                                f"no option for '{task.title}' passed the checks", stats(),
                                history, state["tree"])
        history.append((depth + 1, [n.score for n in state["beam"]]))
    best = state["beam"][0] if problem.tasks else None
    return SearchResult(status, best, reason, stats(), history, state["tree"])
