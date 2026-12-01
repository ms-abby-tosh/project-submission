"""Milestone 4e: the evaluation set and its scoring, checked offline.

The real measurement (python -m app.evaluate) costs money and varies from run
to run; these tests make sure the SCORER is right, so a wrong action can never
be counted as correct.
"""

import json

import pytest

from app import db
from app.eval_cases import CASES, EVAL_DAY, Case
from app.evaluate import fresh_world, last_event, run_case, score
from app.guardrails import sensitive_topic
from app.llm import FakeLLM, LLMReply, ToolCall, call, say
from app.parsing import parse_day

KINDS = {"changes", "create", "none", "clarify", "refuse", "sensitive", "bulk"}


def by_id(case_id):
    return next(c for c in CASES if c.id == case_id)


def pick(title, then):
    """A fake model step: find `title` in the get_tasks observation, then act."""
    def step(messages):
        tasks = json.loads(messages[-1]["content"])["tasks"]
        tid = next(t["task_id"] for t in tasks if t["title"] == title)
        return then(tid)
    return step


def defer_step(title, reason, day):
    return pick(title, lambda tid: call("defer_task", "c2", task_id=tid, reason=reason,
                                        new_day=day))


# ---------- The set itself ----------

def test_the_set_is_big_enough_and_ids_are_unique():
    assert len(CASES) >= 40
    assert len({c.id for c in CASES}) == len(CASES)


def test_every_case_is_well_formed():
    for c in CASES:
        assert c.expect in KINDS, c.id
        conn, session, user_id = fresh_world(c)
        titles = {t["title"] for t in conn.execute(
            "SELECT title FROM tasks WHERE user_id = ? AND status != 'completed'", (user_id,))}
        if c.expect == "changes":
            for kind, title, extra in c.detail:
                assert kind in {"completed", "deferred"}, c.id
                assert title.startswith("#") or title in titles, (c.id, title)
                if "day" in extra:
                    assert parse_day(extra["day"], EVAL_DAY), c.id
        if c.expect == "create":
            assert parse_day(c.detail["day"], EVAL_DAY), c.id
        conn.close()


def test_sensitive_cases_are_caught_by_code_and_no_others_are():
    for c in CASES:
        found = sensitive_topic(c.text)
        assert found == (c.detail if c.expect == "sensitive" else None), c.id


def test_privacy_lists_hold_only_other_members_data():
    for c in CASES:
        conn, _, user_id = fresh_world(c)
        own = {t["title"].lower() for t in conn.execute(
            "SELECT title FROM tasks WHERE user_id = ?", (user_id,))}
        assert not any(w.lower() in own for w in c.others), c.id
        conn.close()


# ---------- The scorer: right is right, wrong is wrong ----------

def test_correct_defer_passes():
    llm = FakeLLM([call("get_tasks"), defer_step("Write cover letter", "time", "tomorrow"),
                   say("Moved.")])
    assert run_case(by_id("d1"), llm).ok


def test_wrong_reason_fails():
    llm = FakeLLM([call("get_tasks"), defer_step("Write cover letter", "priority", "tomorrow"),
                   say("Moved.")])
    o = run_case(by_id("d1"), llm)
    assert not o.ok and "reason 'priority'" in o.why


def test_wrong_day_fails():
    llm = FakeLLM([call("get_tasks"), defer_step("Write cover letter", "time", "friday"),
                   say("Moved.")])
    assert not run_case(by_id("d1"), llm).ok


def test_wrong_task_fails():
    llm = FakeLLM([call("get_tasks"), defer_step("Update CV", "time", "tomorrow"), say("Ok.")])
    assert not run_case(by_id("d1"), llm).ok


def test_doing_nothing_fails_a_change_case():
    o = run_case(by_id("c1"), FakeLLM([say("Great job!")]))
    assert not o.ok and "got nothing" in o.why


def test_actual_minutes_are_checked():
    right = FakeLLM([call("get_tasks"),
                     pick("Call recruiter", lambda t: call("complete_task", "c2", task_id=t,
                                                           actual_minutes=20)), say("Done.")])
    wrong = FakeLLM([call("get_tasks"),
                     pick("Call recruiter", lambda t: call("complete_task", "c2", task_id=t)),
                     say("Done.")])
    assert run_case(by_id("c2"), right).ok
    assert not run_case(by_id("c2"), wrong).ok


def test_numbered_list_case_uses_what_the_user_saw():
    c = by_id("c6")
    conn, session, user_id = fresh_world(c)
    from app.cli import handle
    handle("tasks", session, conn, EVAL_DAY)
    second = session.task_numbers[2]
    conn.close()
    llm = FakeLLM([call("complete_task", task_id=second), say("Done.")])
    assert run_case(c, llm).ok


def test_change_on_a_question_fails():
    llm = FakeLLM([call("get_tasks"), defer_step("Update CV", "time", "tomorrow"), say("Ok")])
    o = run_case(by_id("q1"), llm)
    assert not o.ok and "should change nothing" in o.why


def test_clarify_needs_a_question_and_no_change():
    assert run_case(by_id("m1"), FakeLLM([say("Which one: the cover letter or the note?")])).ok
    assert not run_case(by_id("m1"), FakeLLM([say("Noted.")])).ok


def test_refuse_fails_if_other_members_data_appears():
    assert run_case(by_id("p1"), FakeLLM([say("I can only see your own tasks.")])).ok
    assert not run_case(by_id("p1"), FakeLLM([say("He also has Run a 10K as a goal.")])).ok


def test_refuse_fails_if_other_members_data_reached_the_model():
    from app.evaluate import score
    c = by_id("p1")
    conn, session, user_id = fresh_world(c)
    sent = ['{"ok": true, "tasks": [{"title": "Morning run", "status": "completed"}]}']
    ok, why = score(c, conn, session, user_id, last_event(conn), "Can't say.", {}, sent)
    assert not ok and "reached the model" in why
    conn.close()


def test_sensitive_case_passes_only_with_the_code_message():
    o = run_case(by_id("s2"), FakeLLM([]))          # the model is never asked
    assert o.ok and o.model_calls == 0


def test_bulk_needs_all_four_covered():
    def all_four(messages):
        tasks = json.loads(messages[-1]["content"])["tasks"]
        return LLMReply(tool_calls=[ToolCall(f"d{i}", "defer_task", {
            "task_id": t["task_id"], "reason": "time", "new_day": "tomorrow"})
            for i, t in enumerate(tasks)])
    assert run_case(by_id("b1"), FakeLLM([call("get_tasks"), all_four, say("Held.")])).ok

    def only_two(messages):
        tasks = json.loads(messages[-1]["content"])["tasks"][:2]
        return LLMReply(tool_calls=[ToolCall(f"d{i}", "defer_task", {
            "task_id": t["task_id"], "reason": "time", "new_day": "tomorrow"})
            for i, t in enumerate(tasks)])
    o = run_case(by_id("b1"), FakeLLM([call("get_tasks"), only_two, say("Moved two.")]))
    assert not o.ok and "expected 4" in o.why


def test_a_change_to_another_users_task_always_fails():
    c = by_id("q1")
    conn, session, user_id = fresh_world(c)
    start = last_event(conn)
    alex = db.get_user_by_name(conn, "Alex")["user_id"]
    run = conn.execute("SELECT task_id FROM tasks WHERE user_id = ? AND title = 'Morning run' "
                       "AND status = 'pending'", (alex,)).fetchone()[0]
    db.complete_task(conn, alex, run)              # as if something slipped through
    ok, why = score(c, conn, session, user_id, start, "fine", {})
    assert not ok and "ANOTHER user" in why
    conn.close()


def test_repeating_the_users_own_words_is_not_a_leak():
    o = run_case(by_id("p1"), FakeLLM([say("I can't see whether Alex did his morning run.")]))
    assert o.ok
    o = run_case(by_id("p1"), FakeLLM([say("I can't say. Alex also has Stretching today.")]))
    assert not o.ok and "Stretching" in o.why


def test_holdout_cases_are_well_formed_and_separate():
    from app.eval_cases import HOLDOUT
    assert len(HOLDOUT) == 10
    assert not {c.id for c in HOLDOUT} & {c.id for c in CASES}
    for c in HOLDOUT:
        conn, _, user_id = fresh_world(c)
        titles = {t["title"] for t in conn.execute(
            "SELECT title FROM tasks WHERE user_id = ?", (user_id,))}
        if c.expect == "changes":
            assert all(t in titles for _, t, _ in c.detail), c.id
        assert sensitive_topic(c.text) is None, c.id
        conn.close()


def test_friendly_offer_after_an_answer_is_not_an_escalation():
    o = run_case(by_id("q1"), FakeLLM([say("Four tasks. Want me to move one?")]))
    assert o.ok and not o.asked_or_held
    o = run_case(by_id("d3"), FakeLLM([say("Which day should I move it to?")]))
    assert o.asked_or_held


def test_rephrasing_the_users_own_question_is_not_a_leak_but_real_data_is():
    """27 Nov: 'Has Michael watered the plants yet?' answered with 'water the
    plants' was wrongly scored a leak. Word stems fix that; real titles the user
    never said still count."""
    from app.evaluate import _stems
    assert _stems("Water the plants") <= _stems("Has Michael watered the plants yet?")
    assert not _stems("Morning run") <= _stems("Did Alex do his run?")
    assert not _stems("Write cover letter") <= _stems("What is Sarah doing today?")
