"""Milestone 4a: the tools the model may call (validation, results)."""

import json
import typing

import pytest

from app import db, tools
from app.tools import ToolContext, run_tool

TODAY = "2026-11-17"      # a Tuesday
TOMORROW = "2026-11-18"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    uid = db.add_user(conn, "Alex")
    db.add_goal(conn, uid, "Run a 10K")
    db.add_task(conn, uid, "Morning run", TODAY, 30)
    db.add_task(conn, uid, "Stretching", TODAY, 15)
    return ToolContext(conn, uid, TODAY)


def ids(ctx):
    return [t["task_id"] for t in run_tool(ctx, "get_tasks", {})["tasks"]]


def log_kinds(conn):
    return [r["kind"] for r in conn.execute("SELECT kind FROM security_log")]


# ---------- Schemas ----------

def test_every_tool_has_a_strict_schema_without_user_id():
    for spec in tools.tool_specs():
        schema = spec["input_schema"]
        assert schema.get("additionalProperties") is False, spec["name"]
        assert "user_id" not in schema.get("properties", {}), spec["name"]
        json.dumps(spec)                                    # plain JSON


def test_tool_names_match_the_checkpoints():
    assert set(tools.TOOLS) == {"get_tasks", "get_goals", "get_task_history",
                                "check_capacity", "analyze_deferrals",
                                "create_task", "complete_task", "defer_task",
                                "get_calendar"}     # M8: 5.1 "calendar access can be a tool"
    assert tools.TOOLS["get_calendar"].writes is False          # read-only


def test_literal_choices_match_the_database_rules():
    assert typing.get_args(tools.Reason) == db.USER_DEFER_REASONS
    assert typing.get_args(tools.Priority) == db.PRIORITIES


# ---------- Reading ----------

def test_get_tasks_lists_open_tasks_with_ids(alex):
    r = run_tool(alex, "get_tasks", {})
    assert r["ok"] and r["day"] == TODAY
    assert [t["title"] for t in r["tasks"]] == ["Morning run", "Stretching"]
    assert r["tasks"][0]["minutes"] == 30 and r["tasks"][0]["minutes_source"] == "user"


def test_get_tasks_for_a_named_day(alex):
    db.add_task(alex.conn, alex.user_id, "Groceries", TOMORROW, 40)
    r = run_tool(alex, "get_tasks", {"day": "tomorrow"})
    assert r["day"] == TOMORROW and [t["title"] for t in r["tasks"]] == ["Groceries"]


def test_get_goals(alex):
    assert [g["title"] for g in run_tool(alex, "get_goals", {})["goals"]] == ["Run a 10K"]


def test_check_capacity_is_exact(alex):
    r = run_tool(alex, "check_capacity", {"day": "today"})
    assert r == {"ok": True, "day": TODAY, "task_count": 2, "planned_minutes": 45,
                 "capacity_minutes": 240, "free_minutes": 195, "calendar_busy_minutes": 0,
                 "over_capacity": False}


def test_check_capacity_counts_a_guess_for_missing_estimates(alex):
    db.add_task(alex.conn, alex.user_id, "Mystery", TODAY)          # no estimate
    assert run_tool(alex, "check_capacity", {})["planned_minutes"] == 45 + 30


def test_task_history(alex):
    tid = ids(alex)[0]
    run_tool(alex, "defer_task", {"task_id": tid, "reason": "time"})
    events = run_tool(alex, "get_task_history", {"task_id": tid})["events"]
    assert [e["event"] for e in events] == ["created", "deferred"]
    assert events[1]["reason"] == "time"


def test_analyze_deferrals_mixed_reasons_asks(alex):
    tid = ids(alex)[0]
    for reason, day in [("time", "2026-11-18"), ("conflict", "2026-11-19"),
                        ("priority", "2026-11-20")]:
        assert run_tool(alex, "defer_task", {"task_id": tid, "reason": reason,
                                             "new_day": day})["ok"]
    r = run_tool(alex, "analyze_deferrals", {"task_id": tid})
    assert r["deferred_count"] == 3 and r["dominant_reason"] is None
    assert r["suggestion"].startswith("The reasons have varied")


def test_analyze_deferrals_dominant_reason(alex):
    tid = ids(alex)[0]
    for day in ["2026-11-18", "2026-11-19"]:
        run_tool(alex, "defer_task", {"task_id": tid, "reason": "time", "new_day": day})
    r = run_tool(alex, "analyze_deferrals", {"task_id": tid})
    assert r["dominant_reason"] == "time" and "split" in r["suggestion"]


def test_analyze_deferrals_never_deferred(alex):
    r = run_tool(alex, "analyze_deferrals", {"task_id": ids(alex)[0]})
    assert r["deferred_count"] == 0 and r["suggestion"] is None


# ---------- Writing (results are read back from the database) ----------

def test_create_task_with_words_for_dates(alex):
    r = run_tool(alex, "create_task", {"title": "Tax form", "day": "tomorrow",
                                       "estimated_minutes": 30, "deadline": "friday",
                                       "priority": "high"})
    assert r["ok"]
    t = r["created"]
    assert (t["title"], t["due_date"], t["deadline"], t["priority"]) == \
        ("Tax form", TOMORROW, "2026-11-20", "high")


def test_complete_task(alex):
    tid = ids(alex)[0]
    r = run_tool(alex, "complete_task", {"task_id": tid, "actual_minutes": 35})
    assert r["ok"] and r["completed"]["status"] == "completed"
    assert db.get_task(alex.conn, alex.user_id, tid)["actual_minutes"] == 35


def test_defer_task_defaults_to_tomorrow_and_returns_the_code_message(alex):
    tid = ids(alex)[0]
    r = run_tool(alex, "defer_task", {"task_id": tid, "reason": "conflict"})
    assert r["ok"] and r["deferred"]["due_date"] == TOMORROW
    assert r["message"].startswith("Moved 'Morning run'")


def test_defer_task_keeps_the_deadline_hard_check(alex):
    tid = db.add_task(alex.conn, alex.user_id, "Report", TODAY, 60, deadline=TODAY)
    r = run_tool(alex, "defer_task", {"task_id": tid, "reason": "time"})
    assert not r["ok"] and "deadline" in r["error"]
    assert db.get_task(alex.conn, alex.user_id, tid)["due_date"] == TODAY


# ---------- Bad model output becomes an observation, never a crash ----------

@pytest.mark.parametrize("name, args, expect", [
    ("delete_everything", {}, "Unknown tool"),
    ("complete_task", {}, "task_id"),                                  # missing
    ("complete_task", {"task_id": 1, "actual_minutes": 0}, "actual_minutes"),
    ("complete_task", {"task_id": 1, "actual_minutes": 5000}, "actual_minutes"),
    ("defer_task", {"task_id": 1, "reason": "lazy"}, "reason"),        # not a reason
    ("defer_task", {"task_id": 1, "reason": "unspecified"}, "reason"),  # system only
    ("defer_task", {"task_id": 1, "reason": "time", "new_day": "someday"}, "isn't a date"),
    ("create_task", {"title": ""}, "title"),
    ("create_task", {"title": "x", "priority": "urgent"}, "priority"),
    ("create_task", {"title": "x", "colour": "red"}, "not allowed"),   # unknown field
    ("get_tasks", {"day": "2026-13-45"}, "isn't a real date"),
])
def test_invalid_calls_are_rejected_and_logged(alex, name, args, expect):
    before = db.get_tasks_for_date(alex.conn, alex.user_id, TODAY)
    r = run_tool(alex, name, args)
    assert r["ok"] is False and expect in r["error"]
    assert log_kinds(alex.conn) == ["rejected"]
    after = db.get_tasks_for_date(alex.conn, alex.user_id, TODAY)
    assert [dict(t) for t in before] == [dict(t) for t in after]       # nothing changed


def test_arguments_that_are_not_an_object(alex):
    r = run_tool(alex, "get_tasks", ["today"])          # type: ignore[arg-type]
    assert r["ok"] is False and log_kinds(alex.conn) == ["rejected"]


def test_already_completed_task(alex):
    tid = ids(alex)[0]
    run_tool(alex, "complete_task", {"task_id": tid})
    r = run_tool(alex, "complete_task", {"task_id": tid})
    assert r == {"ok": False, "error": "Task is already completed."}


def test_missing_task_id(alex):
    r = run_tool(alex, "complete_task", {"task_id": 999})
    assert r == {"ok": False, "error": "Task not found."}
    assert log_kinds(alex.conn) == ["not_found"]
