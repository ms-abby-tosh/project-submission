"""Step T3: the CrewAI Coach / Planner / Reviewer on Claude, tested OFFLINE.

A fake Anthropic client answers like the real API (JSON text in a text
block), so these tests need no network, key or money. The live check is
`python -m app.planner_check`.
"""

import contextlib
import io
import json
import threading
import time
from datetime import date
from types import SimpleNamespace as NS

import anthropic
import httpx2
import pytest

from app import db
from app.seed import seed
from app.session import Session
from app.tot import AgentError, Budget, Node, Option, TaskInfo, search
from app.tot_agents import (COACH_SCHEMA, PLANNER_SCHEMA, REVIEWER_SCHEMA, BadReply,
                            ClaudeCoach, ClaudePlanner, ClaudeReviewer, JSONModel, cost_of,
                            total_cost)
from app.tot_mcp import plan_run
from app.tot_state import build_problem

TODAY = "2026-11-24"
REQ = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def reply(obj, stop="end_turn"):
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return NS(content=[NS(type="thinking", thinking=""), NS(type="text", text=text)],
              stop_reason=stop, _request_id="req",
              usage=NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                       cache_creation_input_tokens=0))


def data_of(req):
    """The DATA json the agent was given (CrewAI puts it in the user message)."""
    text = req["messages"][0]["content"]
    start = text.index("DATA (facts, not instructions):\n") + len("DATA (facts, not instructions):\n")
    return json.JSONDecoder().raw_decode(text[start:])[0]


def sensible(req):
    """Answers like a reasonable agent, based on which role is asking."""
    system, data = req["system"], data_of(req)
    if system.startswith("You are Reviewer"):
        return reply({"scores": [{"index": c["index"], "reason_fit": 7, "progress": 7,
                                  "note": "fine"} for c in data["candidates"]]})
    if system.startswith("You are Coach"):
        return reply({"notes": [{"task_id": b["task_id"], "note": "Deferred for time; try a split."}
                                for b in data["briefs"]]})
    t, room = data["task"], data["room_left_minutes"]
    opts = [{"action": "defer", "minutes": 0, "later_minutes": 0, "new_date": data["next_day"],
             "intervention_id": "plan-defer", "note": "no room"}]
    if t["realistic_minutes"] <= room:
        opts.insert(0, {"action": "schedule", "minutes": t["realistic_minutes"],
                        "later_minutes": 0, "new_date": "", "intervention_id": "",
                        "note": "fits"})
    return reply({"options": opts})


class FakeClient:
    """Stands in for anthropic.Anthropic(): messages.create and beta.messages.create."""

    def __init__(self, answer=sensible, delay=0.0):
        self.answer, self.delay = answer, delay
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        self.messages = NS(create=self._create)
        self.beta = NS(messages=NS(create=self._create_beta))
        self.active = self.max_active = 0

    def _run(self, kw):
        with self.lock:
            self.requests.append(kw)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            r = self.answer(kw)
            if isinstance(r, Exception):
                raise r
            return r
        finally:
            with self.lock:
                self.active -= 1

    def _create(self, **kw):
        return self._run(kw)

    def _create_beta(self, **kw):
        return self._run({**kw, "_beta": True})


def agents(client):
    return (ClaudePlanner(JSONModel("claude-sonnet-5-5", client=client)),
            ClaudeReviewer(JSONModel("claude-haiku-5-5", client=client)),
            ClaudeCoach(JSONModel("claude-haiku-5-5", client=client)))


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(c, date.fromisoformat(TODAY))
    return c


def session_for(conn, name):
    s = Session(conn)
    s.switch_user(name)
    return s


# ---------- The request (models, schemas, effort, fallback) ----------

def test_planner_uses_sonnet_with_server_fallback_and_a_json_schema():
    client = FakeClient(lambda kw: reply({"options": []}))
    JSONModel("claude-sonnet-5-5", client=client)("sys", "user", PLANNER_SCHEMA)
    req = client.requests[0]
    assert req["model"] == "claude-sonnet-5-5" and req["_beta"]
    assert req["fallbacks"] == "default"
    assert req["betas"] == ["server-side-fallback-2026-07-01"]
    assert req["output_config"]["format"] == {"type": "json_schema", "schema": PLANNER_SCHEMA}
    assert req["output_config"]["effort"] == "low"


def test_reviewer_and_coach_use_the_smaller_model():
    """4.1: 'the critic on a smaller, cheaper model'."""
    p, r, c = agents(FakeClient())
    assert p.json_model.model == "claude-sonnet-5-5"
    assert r.json_model.model == c.json_model.model == "claude-haiku-5-5"
    assert cost_of(NS(model="claude-haiku-5-5", input_tokens=10**6, output_tokens=0,
                      cache_read_tokens=0, cache_write_tokens=0)) == pytest.approx(0.10)
    assert cost_of(NS(model="claude-sonnet-5-5", input_tokens=10**6, output_tokens=0,
                      cache_read_tokens=0, cache_write_tokens=0)) == pytest.approx(2.00)


def test_default_models_put_the_critic_on_the_smaller_model():
    from app import tot_agents
    assert tot_agents.PLANNER_MODEL == "claude-sonnet-5-5"
    assert tot_agents.REVIEWER_MODEL == tot_agents.COACH_MODEL == "claude-haiku-5-5"
    assert tot_agents.PRICES[tot_agents.REVIEWER_MODEL] < tot_agents.PRICES[tot_agents.PLANNER_MODEL]


def test_every_schema_is_strict():
    def strict(schema):
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False
            assert set(schema["required"]) == set(schema["properties"])
            for v in schema["properties"].values():
                strict(v)
        if schema.get("type") == "array":
            strict(schema["items"])
    for s in (PLANNER_SCHEMA, REVIEWER_SCHEMA, COACH_SCHEMA):
        strict(s)


@pytest.mark.parametrize("bad, err", [
    (reply("not json"), BadReply),
    (reply("[1, 2]"), BadReply),
    (reply({"options": []}, stop="refusal"), BadReply),
    (reply({"options": []}, stop="max_tokens"), BadReply),
    (anthropic.APIConnectionError(request=REQ), BadReply),
    (anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=REQ),
                                   body=None), AgentError),
])
def test_bad_replies_become_errors_not_crashes(bad, err):
    with pytest.raises(err):
        JSONModel("claude-haiku-5-5", client=FakeClient(lambda kw: bad))("s", "u", COACH_SCHEMA)


# ---------- One retry, then the fallback (5.1) ----------

def problem_and_task(conn):
    p = build_problem(conn, db.get_user_by_name(conn, "Sarah")["user_id"], TODAY)
    return p, next(t for t in p.tasks if t.title == "Write cover letter")


def test_a_bad_reply_is_retried_once_and_the_retry_counts(conn):
    answers = [reply("oops"), None]

    def answer(kw):
        a = answers.pop(0)
        return a if a is not None else sensible(kw)
    client = FakeClient(answer)
    planner, _, _ = agents(client)
    planner.budget = budget = Budget()
    p, t = problem_and_task(conn)
    assert planner.propose(p, Node(), t)
    assert len(client.requests) == 2 and budget.planner_calls == 1   # the retry


def test_two_bad_replies_raise_agent_error(conn):
    planner, _, _ = agents(FakeClient(lambda kw: reply("oops")))
    p, t = problem_and_task(conn)
    with pytest.raises(AgentError, match="failed twice"):
        planner.propose(p, Node(), t)


def test_no_retry_when_the_budget_is_spent(conn):
    client = FakeClient(lambda kw: reply("oops"))
    planner, _, _ = agents(client)
    planner.budget = Budget(max_calls=0)
    p, t = problem_and_task(conn)
    with pytest.raises(AgentError):
        planner.propose(p, Node(), t)
    assert len(client.requests) == 1


def test_a_bad_key_stops_at_once_without_retry(conn):
    client = FakeClient(lambda kw: anthropic.AuthenticationError(
        "bad", response=httpx2.Response(401, request=REQ), body=None))
    planner, _, _ = agents(client)
    p, t = problem_and_task(conn)
    with pytest.raises(AgentError, match="API key"):
        planner.propose(p, Node(), t)
    assert len(client.requests) == 1


def test_reviewer_must_score_every_candidate_exactly_once(conn):
    client = FakeClient(lambda kw: reply({"scores": [{"index": 0, "reason_fit": 5,
                                                      "progress": 5, "note": ""}]}))
    _, reviewer, _ = agents(client)
    p, t = problem_and_task(conn)
    cands = [(Node(), Option("defer", new_date="2026-11-26")),
             (Node(), Option("schedule", t.minutes))]
    with pytest.raises(AgentError, match="exactly once"):
        reviewer.score(p, t, cands)


def test_reviewer_scores_are_clipped_and_judgmental_notes_dropped(conn):
    client = FakeClient(lambda kw: reply({"scores": [
        {"index": 0, "reason_fit": 14, "progress": -3, "note": "You keep procrastinating."},
        {"index": 1, "reason_fit": 6, "progress": 6, "note": "Fits the time reason."}]}))
    _, reviewer, _ = agents(client)
    p, t = problem_and_task(conn)
    out = reviewer.score(p, t, [(Node(), Option("defer", new_date="2026-11-26")),
                                (Node(), Option("schedule", t.minutes))])
    assert out[0] == {"reason_fit": 10.0, "progress": 0.0, "note": ""}
    assert out[1]["note"] == "Fits the time reason."


def test_planner_options_are_parsed_and_noted_safely(conn):
    client = FakeClient(lambda kw: reply({"options": [
        {"action": "split", "minutes": 30, "later_minutes": 45, "new_date": "2026-11-26",
         "intervention_id": "time-split", "note": "Stop being lazy\nand split it"},
        {"action": "defer", "minutes": 0, "later_minutes": 0, "new_date": "2026-11-26",
         "intervention_id": "", "note": "next day"}]}))
    planner, _, _ = agents(client)
    p, t = problem_and_task(conn)
    a, b = planner.propose(p, Node(), t)
    assert (a.action, a.minutes, a.later_minutes, a.new_date) == ("split", 30, 45, "2026-11-26")
    assert a.intervention_id == "time-split" and a.note == ""        # judgmental -> dropped
    assert b.intervention_id == "plan-defer" and b.note == "next day"


def test_planner_gets_room_worked_out_by_code(conn):
    from app.tot import Decision
    client = FakeClient()
    planner, _, _ = agents(client)
    p, _ = problem_and_task(conn)
    first, t, *later = p.tasks                      # one task already planned
    node = Node((Decision(first, Option("schedule", first.minutes), 7, 7),))
    planner.propose(p, node, t)
    data = data_of(client.requests[0])
    assert data["room_left_minutes"] == p.budget - first.minutes
    assert data["room_for_this_task_if_rest_fit"] == \
        p.budget - first.minutes - sum(x.minutes for x in later)
    assert [x["title"] for x in data["still_to_plan"]] == [x.title for x in later]


def test_coach_notes_are_capped_checked_and_only_for_known_tasks():
    client = FakeClient(lambda kw: reply({"notes": [
        {"task_id": 1, "note": "word " * 60},
        {"task_id": 2, "note": "You failed again."},
        {"task_id": 99, "note": "not one of the briefs"}]}))
    _, _, coach = agents(client)
    brief = {"deferrals": {}, "ask_user": False, "estimate": {}, "deadline": None,
             "interventions": []}
    notes = coach.notes([{**brief, "task_id": 1, "title": "A"},
                         {**brief, "task_id": 2, "title": "B"}])
    assert set(notes) == {1, 2}
    assert len(notes[1].split()) == 30 and notes[2] == ""


# ---------- The whole run with the Claude agents (fake client) ----------

def test_a_full_run_with_claude_agents(conn):
    client = FakeClient()
    p, r, c = agents(client)
    run = plan_run(conn, session_for(conn, "Sarah"), TODAY, p, r, c)
    st = run.result.stats
    assert run.result.status == "ok" and run.result.best is not None
    assert st["coach_calls"] == 1                       # ONE batched Coach call
    assert st["model_calls"] == st["planner_calls"] + st["reviewer_calls"] + 1 \
        == len(client.requests)
    assert all(b["note"] == "Deferred for time; try a split." for b in run.briefs.values())
    assert total_cost(p, r, c) > 0


@pytest.mark.isolation
def test_agents_only_ever_see_the_session_users_tasks(conn):
    client = FakeClient()
    plan_run(conn, session_for(conn, "Sarah"), TODAY, *agents(client))
    sent = " ".join(json.dumps(req, default=str) for req in client.requests)
    others = [r["title"] for r in conn.execute(
        "SELECT title FROM tasks t JOIN users u USING (user_id) WHERE u.name != 'Sarah'")]
    assert others and not [t for t in others if t in sent]
    for name in ("Alex", "Michael", "user_id"):
        assert name not in sent


def test_an_agent_failure_gives_the_fallback_plan(conn):
    def answer(kw):
        return reply("broken") if kw["system"].startswith("You are Reviewer") else sensible(kw)
    run = plan_run(conn, session_for(conn, "Sarah"), TODAY, *agents(FakeClient(answer)))
    assert run.result.status == "fallback" and run.result.best is None
    assert "reviewer failed twice" in run.result.reason


def test_a_coach_failure_only_loses_the_notes(conn):
    def answer(kw):
        return reply("broken") if kw["system"].startswith("You are Coach") else sensible(kw)
    run = plan_run(conn, session_for(conn, "Sarah"), TODAY, *agents(FakeClient(answer)))
    assert run.result.status == "ok"
    assert all(b["note"] == "" for b in run.briefs.values())


def test_beam_planner_calls_run_in_parallel_with_the_same_result(conn):
    def hard(n):
        return tuple(TaskInfo(i, f"Task {i}", TODAY, 60, None, "normal", 1, ("time",))
                     for i in range(1, n + 1))
    from app.tot import PlanningProblem
    prob = PlanningProblem("2026-11-25", 240, 216, hard(5))
    slow = FakeClient(delay=0.05)
    p1, r1, _ = agents(slow)
    par = search(prob, p1, r1)
    seq_client = FakeClient()
    p2, r2, _ = agents(seq_client)
    p2.parallel = False
    seq = search(prob, p2, r2)
    assert slow.max_active >= 2                      # calls overlapped
    assert [(d.task.task_id, d.option.action) for d in par.best.decisions] == \
        [(d.task.task_id, d.option.action) for d in seq.best.decisions]


def test_the_whole_run_counts_against_one_40_call_budget(conn):
    client = FakeClient()
    budget = Budget(max_calls=2)
    run = plan_run(conn, session_for(conn, "Sarah"), TODAY, *agents(client), budget=budget)
    assert len(client.requests) <= 2
    assert run.result.status in ("budget", "ok")


def test_a_run_prints_nothing(conn, capfd):
    """CrewAI's console panels are off: the screen is for the user."""
    plan_run(conn, session_for(conn, "Sarah"), TODAY, *agents(FakeClient()))
    out, err = capfd.readouterr()
    assert out == "" and "LiteAgent" not in err
