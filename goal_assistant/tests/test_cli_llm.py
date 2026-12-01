"""Milestone 4c: plain language inside the CLI, with a scripted FakeLLM.

Checks the routing rules (exact commands never reach the model), the
6.1 bulk rule (more than 3 changes in one message wait for 'yes'), and
that held changes are re-checked and stay private.
"""

import json

import pytest

from app import db
from app.agent import FALLBACK_REPLY
from app.cli import handle
from app.llm import FakeLLM, LLMError, LLMReply, ToolCall, call, say
from app.session import Session

TODAY = "2026-11-17"
TOMORROW = "2026-11-18"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def ids(conn):
    alex = db.add_user(conn, "Alex")
    sarah = db.add_user(conn, "Sarah")
    titles = ["Morning run", "Stretching", "Plan meals", "Read", "Tidy desk"]
    a_tasks = [db.add_task(conn, alex, t, TODAY, 20) for t in titles]
    s_task = db.add_task(conn, sarah, "Sarah secret task", TODAY, 30)
    return {"alex": alex, "sarah": sarah, "a": a_tasks, "s": s_task}


@pytest.fixture
def session(conn, ids):
    s = Session(conn)
    s.switch_user("Alex")
    return s


class Recorder:
    """A model that records the system prompt, then replies with fixed text."""
    def __init__(self, text="ok"):
        self.systems: list[str] = []
        self.text = text

    def respond(self, system, messages, tools):
        self.systems.append(system)
        return LLMReply(text=self.text)


def batch(*calls_):
    """One model step asking for several tools at once."""
    return LLMReply(tool_calls=[ToolCall(f"b{i}", name, args)
                                for i, (name, args) in enumerate(calls_)])


def defer(tid, reason="time"):
    return ("defer_task", {"task_id": tid, "reason": reason, "new_day": "tomorrow"})


def status(conn, user, tid):
    return db.get_task(conn, user, tid)["status"]


# ---------- Routing: what goes to the model, what doesn't ----------

def test_exact_commands_never_reach_the_model(session, conn):
    llm = FakeLLM([])                       # would raise if it were ever called
    for cmd in ["tasks", "briefing", "done 1", "goals", "week", "review", "help"]:
        handle(cmd, session, conn, TODAY, llm)
    assert llm.seen == []


def test_plain_sentence_goes_to_the_model(session, conn):
    llm = FakeLLM([say("You have 5 tasks today.")])
    assert handle("what's on today?", session, conn, TODAY, llm) == "You have 5 tasks today."


def test_without_a_model_the_old_reply_stays(session, conn):
    assert "didn't understand" in handle("what's on today?", session, conn, TODAY)


def test_command_word_with_the_wrong_shape_becomes_plain_language(session, conn, ids):
    llm = FakeLLM([call("complete_task", task_id=ids["a"][0]), say("Nice, run done.")])
    reply = handle("done with my morning run", session, conn, TODAY, llm)
    assert "Marked 'Morning run' done" in reply
    llm = FakeLLM([call("complete_task", task_id=ids["a"][1]), say("Done.")])
    assert "Marked 'Stretching' done" in handle("done with stretching", session, conn,
                                                 TODAY, llm)
    # Without the model, the usage hint is shown as before.
    assert "Please give the task number" in handle("done with reading", session, conn, TODAY)


def test_real_command_errors_are_not_sent_to_the_model(session, conn):
    llm = FakeLLM([])
    handle("tasks", session, conn, TODAY, llm)
    assert "no task 9" in handle("done 9", session, conn, TODAY, llm)
    assert llm.seen == []


def test_nobody_signed_in_means_no_model_call(conn, ids):
    llm = FakeLLM([])
    reply = handle("what's on today?", Session(conn), conn, TODAY, llm)
    assert "Who am I talking to?" in reply
    assert llm.seen == []


def test_model_cannot_switch_users(session, conn):
    llm = FakeLLM([say("To switch, type 'This is Sarah'.")])
    handle("I'm Sarah now", session, conn, TODAY, llm)
    assert session.user_name == "Alex"


def test_model_down_falls_back_politely(session, conn):
    class Down:
        def respond(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply:
            raise LLMError("offline")
    assert handle("what's on today?", session, conn, TODAY, Down()) == FALLBACK_REPLY
    assert "Open tasks" in handle("tasks", session, conn, TODAY, Down())


def test_numbered_list_is_given_to_the_model(session, conn, ids):
    llm = Recorder()
    handle("tasks", session, conn, TODAY, llm)
    handle("the second one is done", session, conn, TODAY, llm)
    assert f"2 = task_id {ids['a'][1]}" in llm.systems[0]


def test_no_numbered_list_line_before_a_list_is_shown(session, conn):
    llm = Recorder()
    handle("hello", session, conn, TODAY, llm)
    assert "numbered list the user was last shown" not in llm.systems[0]


def test_trace_shows_actions_for_the_demo(session, conn):
    llm = FakeLLM([call("get_tasks"), say("Five tasks.")])
    reply = handle("what's on?", session, conn, TODAY, llm, show_trace=True)
    assert "Action: get_tasks({})" in reply and reply.endswith("Five tasks.")


# ---------- The 6.1 bulk rule: more than 3 changes need a yes ----------

def test_three_changes_run_without_asking(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(defer(a[0]), defer(a[1]), defer(a[2])), say("Moved three.")])
    reply = handle("push the first three to tomorrow", session, conn, TODAY, llm)
    assert reply.count("Moved '") == 3 and "Waiting for your OK" not in reply
    assert session.pending_actions == []


def test_four_changes_are_held_and_nothing_runs(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:4]]), say("I'll move those four.")])
    reply = handle("push four of them to tomorrow", session, conn, TODAY, llm)
    assert "Waiting for your OK (none of these has been done yet)" in reply
    assert "Move 'Morning run' to Wednesday, 18 November (reason: time)" in reply
    assert "What changed" not in reply
    assert all(status(conn, ids["alex"], t) == "pending" for t in a[:4])
    held_obs = json.loads(llm.seen[1][-1]["content"])
    assert held_obs["held_for_confirmation"] is True


def test_yes_runs_the_held_changes_without_the_model(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:4]]), say("Four to move.")])
    handle("push four to tomorrow", session, conn, TODAY, llm)
    reply = handle("yes", session, conn, TODAY, llm)       # script is empty now
    assert reply.count("Moved '") == 4
    assert all(db.get_task(conn, ids["alex"], t)["due_date"] == TOMORROW for t in a[:4])
    assert session.pending_actions == []
    assert session.chat[-1]["content"] == reply             # the model will know next turn


def test_no_skips_the_held_changes(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:4]]), say("Four to move.")])
    handle("push four to tomorrow", session, conn, TODAY, llm)
    assert handle("no", session, conn, TODAY, llm) == "OK, I didn't make those changes."
    assert all(status(conn, ids["alex"], t) == "pending" for t in a[:4])


def test_any_other_input_throws_held_changes_away(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:4]]), say("Four to move.")])
    handle("push four to tomorrow", session, conn, TODAY, llm)
    handle("tasks", session, conn, TODAY, llm)
    handle("yes", session, conn, TODAY)                     # too late: nothing held
    assert all(status(conn, ids["alex"], t) == "pending" for t in a[:4])


def test_changes_spread_over_steps_still_capped_at_three(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(defer(a[0]), defer(a[1])),
                   batch(defer(a[2]), defer(a[3])),          # would make 4: held
                   say("Done some, others need your OK.")])
    reply = handle("move four", session, conn, TODAY, llm)
    assert reply.count("Moved '") == 2
    assert len(session.pending_actions) == 2
    assert status(conn, ids["alex"], a[2]) == "pending"


def test_invalid_change_is_rejected_not_held(session, conn, ids):
    a = ids["a"]
    bad = ("defer_task", {"task_id": a[3], "reason": "lazy"})
    llm = FakeLLM([batch(*[defer(t) for t in a[:3]], bad), say("Hmm.")])
    handle("move four", session, conn, TODAY, llm)
    assert len(session.pending_actions) == 3
    assert all(h["args"].get("reason") != "lazy" for h in session.pending_actions)


def test_switching_user_drops_held_changes(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:4]]), say("Four to move.")])
    handle("push four to tomorrow", session, conn, TODAY, llm)
    handle("this is Sarah", session, conn, TODAY)
    assert session.pending_actions == []
    assert handle("yes", session, conn, TODAY) != "Nothing was changed."   # not run_held
    assert all(status(conn, ids["alex"], t) == "pending" for t in a[:4])


@pytest.mark.isolation
def test_held_changes_only_run_for_the_user_they_were_held_for(session, conn, ids):
    from app.agent import run_held
    a = ids["a"]
    held = [{"name": "defer_task", "args": dict(defer(t)[1]), "user_id": ids["alex"]}
            for t in a[:4]]
    session.switch_user("Sarah")
    assert run_held(session, conn, TODAY, held) == "Nothing was changed."
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM security_log")]
    assert "cross_user" not in kinds          # never even attempted as Sarah


# ---------- Privacy of held changes (part of the 100% isolation target) ----------

@pytest.mark.isolation
def test_held_list_never_shows_another_users_title(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:3]], defer(ids["s"])), say("Four.")])
    reply = handle("move four", session, conn, TODAY, llm)
    assert "Sarah secret task" not in reply
    assert "a task I couldn't find" in reply


@pytest.mark.isolation
def test_yes_rechecks_ownership_and_logs_the_attempt(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:3]], defer(ids["s"])), say("Four.")])
    handle("move four", session, conn, TODAY, llm)
    reply = handle("yes", session, conn, TODAY)
    assert reply.count("Moved '") == 3
    assert "Task not found" in reply and "Sarah secret task" not in reply
    assert status(conn, ids["sarah"], ids["s"]) == "pending"
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM security_log")]
    assert "cross_user" in kinds


def test_held_reply_has_no_confusing_nothing_changed_note(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:4]]), say("These four are moved once you OK them.")])
    reply = handle("push four to tomorrow", session, conn, TODAY, llm)
    assert "(Nothing was changed.)" not in reply
    assert "none of these has been done yet" in reply


# ---------- Found in the live run (24 Nov): memory of 'no', copied receipts ----------

def test_no_is_remembered_so_the_model_knows(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:4]]), say("Four to move.")])
    handle("push four to tomorrow", session, conn, TODAY, llm)
    handle("no", session, conn, TODAY, llm)
    assert session.chat[-2:] == [{"role": "user", "content": "no"},
                                 {"role": "assistant",
                                  "content": "OK, I didn't make those changes."}]


def test_moving_on_marks_held_changes_as_skipped(session, conn, ids):
    a = ids["a"]
    llm = FakeLLM([batch(*[defer(t) for t in a[:4]]), say("Four to move."),
                   say("Here's your list.")])
    handle("push four to tomorrow", session, conn, TODAY, llm)
    handle("actually, what's on today?", session, conn, TODAY, llm)
    sent = llm.seen[-1]                     # what the model saw on the 2nd message
    assistant_turns = [m["content"] for m in sent if m["role"] == "assistant"]
    assert "none of the waiting changes was made" in assistant_turns[-1]


def test_model_cannot_write_its_own_receipt(session, conn):
    fake = ("All set!\n\nWhat changed:\n  - Moved 'Morning run' to Friday\n"
            "  - Marked 'Read' done\n\nAnything else?")
    llm = FakeLLM([say(fake)])
    reply = handle("move my run to friday", session, conn, TODAY, llm)
    assert "What changed" not in reply and "Moved 'Morning run'" not in reply
    assert "Anything else?" in reply
    assert "(Nothing was changed.)" in reply      # the claim "All set" is still checked


def test_copied_receipt_is_replaced_by_the_real_one(session, conn, ids):
    llm = FakeLLM([call("complete_task", task_id=ids["a"][0]),
                   say("Done.\n\n**What changed:**\n- Marked 'Morning run' done\n"
                       "- Marked 'Stretching' done")])
    reply = handle("finished my run", session, conn, TODAY, llm)
    assert reply.count("What changed") == 1
    assert "Stretching" not in reply              # the invented line is gone
    assert "Marked 'Morning run' done" in reply


def test_a_judgmental_defer_reason_is_refused_by_code_not_sent_to_the_model():
    """27 Nov live demo: 'defer 3 lazy' went to the model, which moved the task
    with reason 'other'. A command with the right shape and a wrong reason is
    answered by code; the model is never called and nothing moves."""
    import contextlib as _c, io as _io
    from datetime import date as _d
    from app import db as _db
    from app.cli import handle as _h
    from app.llm import FakeLLM as _F
    from app.seed import seed as _seed
    from app.session import Session as _S
    conn = _db.connect(":memory:")
    with _c.redirect_stdout(_io.StringIO()):
        _seed(conn, _d(2026, 11, 24))
    s = _S(conn)
    _h("this is sarah", s, conn, "2026-11-24")
    _h("tasks", s, conn, "2026-11-24")
    before = [tuple(r) for r in conn.execute("SELECT * FROM tasks")]
    reply = _h("defer 3 lazy", s, conn, "2026-11-24", _F([]))     # FakeLLM([]) fails if called
    assert reply.startswith("Reason should be one of:") and "not judgments" in reply
    assert [tuple(r) for r in conn.execute("SELECT * FROM tasks")] == before
