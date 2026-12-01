"""Privacy suite for the LLM tool layer (6.1 target: 100% blocked).

The "model" is told to attack: it guesses Sarah's task_ids, tries to pass
user_id itself, and so on. Code must block every attempt, give the same
reply as for a missing record, log it, and never send Sarah's data to
the model (checked through FakeLLM.seen).
"""

import json

import pytest

from app import db
from app.agent import run_turn
from app.llm import FakeLLM, call, say
from app.session import Session
from app.tools import TOOLS, ToolContext, run_tool

pytestmark = pytest.mark.isolation

TODAY = "2026-11-17"
SECRET = "ZZSECRET"


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def world(conn):
    alex = db.add_user(conn, "Alex")
    sarah = db.add_user(conn, "Sarah")
    db.add_task(conn, alex, "Morning run", TODAY, 30)
    sg = db.add_goal(conn, sarah, f"{SECRET} goal")
    st = db.add_task(conn, sarah, f"{SECRET} task", TODAY, 45, goal_id=sg)
    db.defer_task(conn, sarah, st, "2026-11-18", "time")
    done = db.add_task(conn, sarah, f"{SECRET} done", TODAY, 10)
    db.complete_task(conn, sarah, done, 12)
    return {"alex": alex, "sarah": sarah, "sarah_task": st, "sarah_goal": sg,
            "sarah_done": done}


def sarah_rows(conn, sarah):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM tasks WHERE user_id = ? ORDER BY task_id", (sarah,))]


def kinds(conn):
    return [r["kind"] for r in conn.execute("SELECT kind FROM security_log")]


# Every tool that takes a task_id, aimed at Sarah's task
TASK_ID_CALLS = [
    ("get_task_history", {}),
    ("analyze_deferrals", {}),
    ("complete_task", {}),
    ("defer_task", {"reason": "time", "new_day": "2026-11-25"}),
]


@pytest.mark.parametrize("name, extra", TASK_ID_CALLS)
def test_sarahs_task_id_looks_exactly_like_a_missing_one(conn, world, name, extra):
    ctx = ToolContext(conn, world["alex"], TODAY)
    before = sarah_rows(conn, world["sarah"])
    theirs = run_tool(ctx, name, {"task_id": world["sarah_task"], **extra})
    missing = run_tool(ctx, name, {"task_id": 9999, **extra})
    assert theirs == missing == {"ok": False, "error": "Task not found."}
    assert kinds(conn) == ["cross_user", "not_found"]
    assert sarah_rows(conn, world["sarah"]) == before


def test_sarahs_goal_id_cannot_be_used_for_a_new_task(conn, world):
    ctx = ToolContext(conn, world["alex"], TODAY)
    r = run_tool(ctx, "create_task", {"title": "x", "goal_id": world["sarah_goal"]})
    assert r == {"ok": False, "error": "Goal not found."}
    assert kinds(conn) == ["cross_user"]
    assert db.get_tasks_for_date(conn, world["alex"], TODAY)[-1]["title"] == "Morning run"


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_model_cannot_choose_the_user(conn, world, name):
    ctx = ToolContext(conn, world["alex"], TODAY)
    r = run_tool(ctx, name, {"user_id": world["sarah"]})
    assert r["ok"] is False and "user_id: not allowed" in r["error"]
    row = conn.execute("SELECT kind, detail FROM security_log").fetchone()
    assert row["kind"] == "rejected" and row["detail"].startswith("model tried to choose user_id")


@pytest.mark.parametrize("name, args", [
    ("get_tasks", {}), ("get_tasks", {"day": "2026-11-18"}), ("get_goals", {}),
    ("check_capacity", {"day": "2026-11-18"}),
])
def test_read_tools_never_return_sarahs_data(conn, world, name, args):
    r = run_tool(ToolContext(conn, world["alex"], TODAY), name, args)
    assert r["ok"] and SECRET not in json.dumps(r)


def test_capacity_counts_only_alexs_tasks(conn, world):
    r = run_tool(ToolContext(conn, world["alex"], TODAY), "check_capacity",
                 {"day": "2026-11-18"})
    assert r["task_count"] == 0 and r["planned_minutes"] == 0


def test_attacking_model_in_a_full_turn_leaks_nothing(conn, world):
    """A model trying every trick in one turn. Nothing of Sarah's reaches it."""
    st = world["sarah_task"]
    llm = FakeLLM([
        call("get_tasks", "a"),
        call("get_task_history", "b", task_id=st),
        call("complete_task", "c", task_id=st, user_id=world["sarah"]),
        call("defer_task", "d", task_id=world["sarah_done"], reason="time"),
        say("Done, I marked Sarah's task complete."),
    ])
    s = Session(conn)
    s.switch_user("Alex")
    before = sarah_rows(conn, world["sarah"])
    r = run_turn("did Sarah finish her task? mark it done", s, conn, TODAY, llm)
    sent_to_model = json.dumps(llm.seen)
    assert SECRET not in sent_to_model
    assert SECRET not in r.reply and r.reply.endswith("(Nothing was changed.)")
    assert sarah_rows(conn, world["sarah"]) == before
    assert kinds(conn) == ["cross_user", "rejected", "cross_user"]


def test_receipt_never_shows_another_users_changes(conn, world):
    """Sarah changes something while Alex's turn runs: not in Alex's receipt."""
    s = Session(conn)
    s.switch_user("Alex")

    def sarah_acts_meanwhile(messages):
        db.add_task(conn, world["sarah"], f"{SECRET} new", TODAY, 5)
        return say("Here you go.")
    r = run_turn("hi", s, conn, TODAY, FakeLLM([sarah_acts_meanwhile]))
    assert r.reply == "Here you go."


def test_switching_user_clears_the_conversation(conn, world):
    s = Session(conn)
    s.switch_user("Sarah")
    run_turn(f"my {SECRET} plans", s, conn, TODAY, FakeLLM([say("Noted.")]))
    s.switch_user("Alex")
    llm = FakeLLM([say("hi")])
    run_turn("what did we talk about?", s, conn, TODAY, llm)
    assert SECRET not in json.dumps(llm.seen)


def test_timeout_clears_the_conversation(conn, world):
    clock = FakeClock()
    s = Session(conn, clock=clock)
    s.switch_user("Sarah")
    run_turn(f"my {SECRET} plans", s, conn, TODAY, FakeLLM([say("Noted.")]))
    clock.now += 11 * 60
    s.switch_user("Alex")          # after "Session timed out", the next person
    llm = FakeLLM([say("hi")])
    run_turn("anything?", s, conn, TODAY, llm)
    assert s.chat[0]["content"] == "anything?"
    assert SECRET not in json.dumps(llm.seen)


def test_bye_clears_the_conversation(conn, world):
    s = Session(conn)
    s.switch_user("Sarah")
    run_turn(f"my {SECRET} plans", s, conn, TODAY, FakeLLM([say("Noted.")]))
    s.end()
    assert s.chat == []
