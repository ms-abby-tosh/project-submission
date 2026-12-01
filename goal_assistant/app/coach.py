"""The Coach: one brief per task for the Planner (Checkpoint 5.1).

5.1: "Coach (deferral analyst): reads task history and retrieves strategies
(search_context). Produces a coaching brief per task: deferral pattern by
reason, suggested interventions with their measured success rate, and a
corrected duration estimate." The brief goes ONE WAY, Coach -> Planner.

Every fact in the brief (counts, rates, minutes) is worked out by CODE from
the database, read through the MCP state server, so none of it can be made
up. 6.1: "Coach is read-only". The model version (Step T3) may only add
a short note in words on top of these facts.

Strategies come from the 40-card library (app/strategies.py) through the MCP
tool search_context: ranked by meaning (app/retrieval.py) when retrieval is on.
Each has a stable intervention_id (6.1: "retrieved strategies ... cite an
intervention_id"). The user's similar past tasks (3.1, top-5) come the same way.
"""

from collections import Counter
from typing import Protocol

from app.review import dominant_reason
from app.strategies import CARDS, REASONS
from app.tot import MIN_OUTCOMES, TaskInfo, latest_reason

TOP_K = 3                      # 3.1: top-3 strategies
ASK_AFTER = 3                  # 6.1: >=3 mixed-reason deferrals -> ask the user
NOT_ABOUT_THE_USER = {"capacity", "unspecified", "other"}   # say nothing about the cause

def search_cards(reason: str, k: int = TOP_K) -> list[dict]:
    """search_context WITHOUT the embedding model (tests, or retrieval off): the
    library's cards for this pattern, unranked. With retrieval on, the MCP
    server uses app.retrieval instead (ranked by meaning)."""
    if reason in REASONS:
        picked = [c for c in CARDS if c.reason == reason]
    elif reason in ("mixed", "none"):
        first = "any-ask-user" if reason == "mixed" else "any-schedule"
        picked = sorted((c for c in CARDS if c.reason == "any"),
                        key=lambda c: c.intervention_id != first)
    else:
        picked = []
    return [{"intervention_id": c.intervention_id, "action": c.action, "text": c.text,
             "similarity": None, "fallback": False} for c in picked[:max(0, k)]]


def needs_brief(task: TaskInfo) -> bool:
    """Only tasks with a real decision to make get a brief (the others are
    planned by code with no model call). Same idea as tot.is_obvious."""
    return task.deferred_count > 0 or bool(task.deadline)


def pattern_of(reasons: list[str]) -> str:
    """'time', 'conflict', ... when one reason is behind more than half of the
    informative deferrals; 'mixed' when they vary; 'none' when there are none."""
    known = [r for r in reasons if r not in NOT_ABOUT_THE_USER]
    if not known:
        return "none"
    return dominant_reason(known) or "mixed"


def build_brief(task: TaskInfo, history: dict, cards: list[dict], rates: dict,
                session_id: str, similar: list[dict] | None = None) -> dict:
    """The brief, from facts only.

    history: the get_task_history result (events + estimate)
    cards:   the search_context result for this task's pattern
    rates:   (action, reason) -> (done, shown), this user's measured outcomes
    """
    reasons = [e["reason"] for e in history["events"]
               if e["event_type"] == "deferred" and e["reason"]]
    pattern = pattern_of(reasons)
    rate_reason = latest_reason(task)
    interventions = []
    for c in cards:
        done, shown = rates.get((c["action"], rate_reason), (0, 0))
        measured = shown >= MIN_OUTCOMES          # 4.1: neutral until there's data
        interventions.append({**c, "done": done, "shown": shown,
                              "success_rate": round(done / shown, 2) if measured else None})
    # Measured ones first, best rate first; unmeasured keep the card order.
    interventions.sort(key=lambda i: -(i["success_rate"] if i["success_rate"] is not None
                                       else -1))
    est = history["estimate"]
    return {
        "session_id": session_id,                 # 5.1: messages are tagged
        "task_id": task.task_id,
        "title": task.title,
        "deferrals": {"count": task.deferred_count,
                      "by_reason": dict(Counter(reasons)),
                      "pattern": pattern},
        # 6.1: three or more deferrals for mixed reasons -> ask, don't guess.
        "ask_user": pattern == "mixed" and len(reasons) >= ASK_AFTER,
        "estimate": {"minutes": task.minutes, "user_said": est["user_said"],
                     "usual": est["usual"], "source": est["source"],
                     "based_on": est["based_on"]},
        "deadline": task.deadline,
        "interventions": interventions,
        # 3.1: the user's own most similar completed tasks (title, actual minutes)
        "similar_tasks": [{"title": t["title"], "actual_minutes": t["actual_minutes"],
                           "similarity": t["similarity"]} for t in (similar or [])][:5],
        "note": "",                               # T3: the model's short note
    }


class Coach(Protocol):
    def notes(self, briefs: list[dict]) -> dict[int, str]: ...   # task_id -> note


class CodeCoach:
    """No model: no notes. The facts are the brief."""

    def notes(self, briefs: list[dict]) -> dict[int, str]:
        return {}
