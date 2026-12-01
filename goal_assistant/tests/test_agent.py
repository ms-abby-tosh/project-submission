"""Milestone 4a: the ReAct loop, driven by a scripted FakeLLM (no internet)."""

import json

import pytest

from app import db
from app.agent import (FALLBACK_REPLY, LIMIT_REPLY, MAX_TOOL_CALLS, SYSTEM_PROMPT,
                       run_turn)
from app.llm import FakeLLM, LLMError, LLMReply, ToolCall, call, say
from app.session import NoActiveUser, Session

TODAY = "2026-11-17"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def session(conn):
    alex = db.add_user(conn, "Alex")
    db.add_task(conn, alex, "Morning run", TODAY, 30)
    db.add_task(conn, alex, "Stretching", TODAY, 15)
    s = Session(conn)
    s.switch_user("Alex")
    return s


def last_tool_result(messages):
    return json.loads(messages[-1]["content"])


def find_task(title):
    """A scripted 'model' step that reads the get_tasks observation."""
    def step(messages):
        tasks = last_tool_result(messages)["tasks"]
        tid = next(t["task_id"] for t in tasks if t["title"] == title)
        return call("complete_task", "c2", task_id=tid)
    return step


def test_complete_by_name_full_loop(session, conn):
    llm = FakeLLM([call("get_tasks"), find_task("Morning run"),
                   say("Nice work, your morning run is done.")])
    r = run_turn("I finished my morning run", session, conn, TODAY, llm)
    assert r.tool_calls == 2
    assert r.reply == ("Nice work, your morning run is done.\n\n"
                       "What changed:\n  - Marked 'Morning run' done")
    run = db.get_task(conn, session.current_user_id(), 1)
    assert run["status"] == "completed"
    assert r.trace[0] == "Action: get_tasks({})"


def test_model_sees_only_its_observations_and_the_tool_list(session, conn):
    llm = FakeLLM([call("get_tasks"), say("You have 2 tasks.")])
    run_turn("what's on today?", session, conn, TODAY, llm)
    first, second = llm.seen
    assert first == [{"role": "user", "content": "what's on today?"}]
    assert second[-1]["role"] == "tool" and second[-1]["name"] == "get_tasks"


def test_read_only_turn_has_no_receipt(session, conn):
    llm = FakeLLM([call("check_capacity"), say("You have about 45 min planned.")])
    r = run_turn("how busy am I?", session, conn, TODAY, llm)
    assert r.reply == "You have about 45 min planned."


def test_false_confirmation_is_corrected_by_code(session, conn):
    """The model claims success without calling any tool."""
    llm = FakeLLM([say("Done! I've marked your run as completed.")])
    r = run_turn("I finished my run", session, conn, TODAY, llm)
    assert r.reply.endswith("(Nothing was changed.)")
    assert db.get_task(conn, session.current_user_id(), 1)["status"] == "pending"


def test_failed_tool_then_claim_is_corrected(session, conn):
    llm = FakeLLM([call("complete_task", task_id=999), say("Marked it done.")])
    r = run_turn("done with the thing", session, conn, TODAY, llm)
    assert "What changed" not in r.reply and r.reply.endswith("(Nothing was changed.)")


def test_validation_error_lets_the_model_correct_itself(session, conn):
    def fix(messages):
        assert "reason" in last_tool_result(messages)["error"]
        return call("defer_task", "c2", task_id=2, reason="time")
    llm = FakeLLM([call("defer_task", task_id=2, reason="busy"), fix,
                   say("Moved stretching to tomorrow.")])
    r = run_turn("push stretching, no time", session, conn, TODAY, llm)
    assert "Moved 'Stretching' to Wednesday, 18 November (reason: time)" in r.reply
    assert r.tool_calls == 2


def test_tool_call_limit_stops_runaway_loops(session, conn):
    llm = FakeLLM([call("get_tasks", f"c{i}") for i in range(20)])
    r = run_turn("loop forever", session, conn, TODAY, llm)
    assert r.tool_calls == MAX_TOOL_CALLS == 6
    assert r.reply == LIMIT_REPLY


def test_a_batch_that_would_pass_the_limit_does_not_run_at_all(session, conn):
    batch = LLMReply(tool_calls=[ToolCall(f"c{i}", "complete_task", {"task_id": 1})
                                 for i in range(7)])
    r = run_turn("x", session, conn, TODAY, FakeLLM([batch]))
    assert r.tool_calls == 0 and r.reply == LIMIT_REPLY
    assert db.get_task(conn, session.current_user_id(), 1)["status"] == "pending"


def test_changes_made_before_the_limit_are_still_reported(session, conn):
    steps = [call("complete_task", "c0", task_id=1)] + \
            [call("get_tasks", f"c{i}") for i in range(1, 20)]
    r = run_turn("x", session, conn, TODAY, FakeLLM(steps))
    assert r.reply == LIMIT_REPLY + "\n\nWhat changed:\n  - Marked 'Morning run' done"


def test_model_unreachable_falls_back_to_commands(session, conn):
    class Broken:
        def respond(self, system, messages, tools):
            raise LLMError("no network")
    r = run_turn("hello", session, conn, TODAY, Broken())
    assert r.reply == FALLBACK_REPLY


def test_empty_model_reply_gets_a_polite_default(session, conn):
    r = run_turn("hmm", session, conn, TODAY, FakeLLM([say("")]))
    assert r.reply == "Sorry, I'm not sure how to help with that."


def test_several_changes_in_one_turn_all_listed(session, conn):
    two = LLMReply(tool_calls=[ToolCall("a", "complete_task", {"task_id": 1}),
                               ToolCall("b", "create_task", {"title": "Ice bath",
                                                             "day": "tomorrow"})])
    r = run_turn("x", session, conn, TODAY, FakeLLM([two, say("All set.")]))
    assert r.reply.endswith("  - Marked 'Morning run' done\n"
                            "  - Added 'Ice bath' for Wednesday, 18 November")


def test_conversation_memory_carries_to_the_next_turn(session, conn):
    run_turn("my run went well", session, conn, TODAY, FakeLLM([say("Glad to hear it.")]))
    llm = FakeLLM([say("ok")])
    run_turn("and stretching?", session, conn, TODAY, llm)
    assert [m["content"] for m in llm.seen[0]] == \
        ["my run went well", "Glad to hear it.", "and stretching?"]


def test_conversation_memory_is_capped(session, conn):
    for i in range(12):
        run_turn(f"msg {i}", session, conn, TODAY, FakeLLM([say("ok")]))
    assert len(session.chat) == 10 and session.chat[0]["content"] == "msg 7"


def test_system_prompt_names_today_and_the_user(session, conn):
    seen = {}

    class Spy(FakeLLM):
        def respond(self, system, messages, tools):
            seen["system"], seen["tools"] = system, tools
            return say("hi")
    run_turn("hi", session, conn, TODAY, Spy([]))
    assert "Today is Tuesday, 17 November 2026 (2026-11-17)" in seen["system"]
    assert "talking to Alex" in seen["system"]
    assert len(seen["tools"]) == 9
    assert SYSTEM_PROMPT.count("{name}") >= 2


def test_nobody_signed_in(conn):
    db.add_user(conn, "Alex")
    llm = FakeLLM([say("hi")])
    with pytest.raises(NoActiveUser):
        run_turn("what's on today?", Session(conn), conn, TODAY, llm)
    assert llm.seen == []                    # the model was never even asked
