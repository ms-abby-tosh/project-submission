"""Code-only Planner and Reviewer for the Tree-of-Thought search.

Used in tests (free, offline, the same every time) and as the BASELINE for
the stress test in Step T5: the real CrewAI agents must do at least as well.
They follow the same rules the agents are asked to follow: match the
decision to WHY the task was deferred (2.1 / TA feedback), without assuming
anything about motivation.
"""

from collections import Counter
from dataclasses import replace

from app.tot import (SPLIT_MIN_PART, quietest_day, SPLIT_MIN_TASK, Node, Option, PlanningProblem,
                     TaskInfo, add_days)

# The decision that usually suits each deferral reason (review.py SUGGESTIONS).
FITS = {
    "time": {"split": 9, "shrink": 8, "schedule": 6, "defer": 5},
    "unclear": {"shrink": 9, "split": 7, "schedule": 5},
    "conflict": {"move": 9, "defer": 6, "schedule": 5},
    "priority": {"lower_priority": 9, "move": 6, "defer": 6},
    "blocked": {"move": 8, "defer": 7, "schedule": 3},
}


def main_reason(task: TaskInfo) -> str | None:
    known = [r for r in task.reasons if r not in ("unspecified", "capacity", "other")]
    if not known:
        return None
    top, n = Counter(known).most_common(1)[0]
    return top if n > len(known) / 2 else None


def cite(problem: PlanningProblem, task: TaskInfo, o: Option) -> Option:
    """Attach the intervention_id of the Coach card with the same action (6.1:
    strategies cite an intervention_id), or a generic one ('plan-<action>')."""
    cards = problem.briefs.get(task.task_id, {}).get("interventions", [])
    iid = next((c["intervention_id"] for c in cards if c["action"] == o.action),
               f"plan-{o.action}")
    return replace(o, intervention_id=iid)


class CodePlanner:
    """Proposes up to 3 plausible, different decisions for one task."""
    def __init__(self):
        self.calls = 0

    def propose(self, problem: PlanningProblem, node: Node, task: TaskInfo) -> list[Option]:
        self.calls += 1
        p, room = problem.plan_date, problem.budget - node.planned
        reason = main_reason(task)
        out: list[Option] = []
        if task.minutes <= room:
            out.append(Option("schedule", task.minutes, note="fits today"))
        first = min(room // 15 * 15, task.minutes - SPLIT_MIN_PART)
        if task.minutes >= SPLIT_MIN_TASK and first >= SPLIT_MIN_PART:
            out.append(Option("split", first, task.minutes - first, add_days(p, 1),
                              note="a first part now, the rest the next day"))
        if reason in ("time", "unclear") and task.deferred_count >= 2:
            out.append(Option("shrink", max(15, task.minutes // 2),
                              note="a smaller first step"))
        if reason == "conflict":       # M8: to the quietest day on the calendar
            out.append(Option("move", new_date=quietest_day(problem, task),
                              note="a different, quieter day"))
        if reason == "priority":
            out.append(Option("lower_priority", new_date=add_days(p, 3),
                              note="other things matter more now"))
        if problem.free_by_day.get(add_days(p, 1), 1) == 0:     # M8: next day blocked
            out.append(Option("move", new_date=quietest_day(problem, task, first=2, last=8),
                              note="the next day is blocked on the calendar"))
        else:
            out.append(Option("defer", new_date=add_days(p, 1), note="no room today"))
        seen, unique = set(), []
        for o in out:
            if o.action not in seen:
                seen.add(o.action)
                unique.append(o)
        return [cite(problem, task, o) for o in unique[:3]]


class CodeReviewer:
    """Scores reason fit and weekly progress, one batch per call."""
    def __init__(self, fixed: float | None = None):
        self.calls = 0
        self.fixed = fixed          # tests: give every option the same score

    def score(self, problem: PlanningProblem, task: TaskInfo,
              candidates: list[tuple[Node, Option]]) -> list[dict]:
        self.calls += 1
        reason = main_reason(task)
        out = []
        for _, o in candidates:
            if self.fixed is not None:
                out.append({"reason_fit": self.fixed, "progress": self.fixed, "note": "fixed"})
                continue
            fit = FITS.get(reason, {"schedule": 8}).get(o.action, 5) if reason else (
                8 if o.action == "schedule" else 5)
            planned = o.minutes > 0
            prog = (9 if planned else 3) if task.has_target else (7 if planned else 6)
            out.append({"reason_fit": fit, "progress": prog,
                        "note": f"{o.action} for reason {reason or 'none'}"})
        return out
