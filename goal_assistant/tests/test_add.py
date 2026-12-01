import pytest

from app import db
from app.cli import handle
from app.parsing import ParseError, parse_add_task, parse_day
from app.session import Session

TODAY = "2026-11-17"      # a Tuesday


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    return db.add_user(conn, "Alex")


@pytest.fixture
def session(conn, alex):
    s = Session(conn)
    s.switch_user("Alex")
    return s


def say(text, session, conn):
    return handle(text, session, conn, TODAY)


# ---------- parse_day ----------

@pytest.mark.parametrize("word, expected", [
    ("today", "2026-11-17"),
    ("tomorrow", "2026-11-18"),
    ("Friday", "2026-11-20"),
    ("monday", "2026-11-23"),
    ("tuesday", "2026-11-24"),        # today's weekday = next week
    ("2026-12-01", "2026-12-01"),
    ("report", None),
    ("45m", None),
])
def test_parse_day(word, expected):
    assert parse_day(word, TODAY) == expected


def test_parse_day_rejects_impossible_date():
    with pytest.raises(ParseError):
        parse_day("2026-02-30", TODAY)


# ---------- parse_add_task ----------

@pytest.mark.parametrize("typed, expected", [
    ("Call the bank", ("Call the bank", TODAY, None, None)),
    ("Write report tomorrow 45m", ("Write report", "2026-11-18", 45, None)),
    ("Write report 45 min tomorrow", ("Write report", "2026-11-18", 45, None)),
    ("Spanish practice friday 20 min goal 1", ("Spanish practice", "2026-11-20", 20, 1)),
    ("Spanish practice goal 2 30mins", ("Spanish practice", TODAY, 30, 2)),
    ("Read 30 pages", ("Read 30 pages", TODAY, None, None)),   # '30' without 'min' stays in title
    ("Plan for monday", ("Plan for", "2026-11-23", None, None)),  # known limit, shown back to user
])
def test_parse_add_task(typed, expected):
    assert parse_add_task(typed.split(), TODAY)[:4] == expected


@pytest.mark.parametrize("typed, message", [
    ("", "What's the task?"),
    ("tomorrow 45m", "What's the task?"),
    ("Run 0m", "between 1 and 1440"),
    ("Run 2000m", "between 1 and 1440"),
    ("Run 2026-11-01", "already passed"),
])
def test_parse_add_task_errors(typed, message):
    with pytest.raises(ParseError, match=message):
        parse_add_task(typed.split(), TODAY)


# ---------- add goal / goals ----------

def test_add_goal_and_list(conn, session):
    assert say("add goal Learn Spanish", session, conn) == \
        "Added goal 'Learn Spanish'. Say 'goals' to see your goals."
    say("add goal Run a 10K", session, conn)
    assert say("goals", session, conn) == "Your goals:\n  1. Learn Spanish\n  2. Run a 10K"


def test_add_goal_keeps_capitals(conn, session):
    assert "'Read The Hobbit'" in say("add goal Read The Hobbit", session, conn)


def test_add_goal_needs_a_title(conn, session):
    assert say("add goal", session, conn) == "Goal title cannot be empty."


def test_no_goals_yet(conn, session):
    assert "No goals yet" in say("goals", session, conn)


# ---------- add task ----------

def test_add_task_reads_back_what_was_understood(conn, session, alex):
    reply = say("add task Write report tomorrow 45m", session, conn)
    assert reply == ("Added 'Write report' for Wednesday, 18 November (45 min). "
                     "Say 'tasks' to see your list.")
    assert db.get_tasks_for_date(conn, alex, "2026-11-18")[0]["estimated_minutes"] == 45


def test_add_task_without_estimate(conn, session):
    assert "(no time estimate yet)" in say("add task Call the bank", session, conn)


def test_add_task_linked_to_goal(conn, session, alex):
    say("add goal Learn Spanish", session, conn)
    say("goals", session, conn)
    reply = say("add task Spanish practice friday 20m goal 1", session, conn)
    assert "toward 'Learn Spanish'" in reply
    task = db.get_tasks_for_date(conn, alex, "2026-11-20")[0]
    assert task["goal_id"] == db.get_goals(conn, alex)[0]["goal_id"]


def test_add_task_goal_needs_list_first(conn, session):
    say("add goal Learn Spanish", session, conn)
    assert "Say 'goals' first" in say("add task Practice goal 1", session, conn)


def test_add_task_unknown_goal_number(conn, session):
    say("add goal Learn Spanish", session, conn)
    say("goals", session, conn)
    assert "There's no goal 5" in say("add task Practice goal 5", session, conn)


def test_added_task_appears_in_tasks_and_briefing(conn, session):
    say("add task Morning run 30m", session, conn)
    assert "1. Morning run (30 min)" in say("tasks", session, conn)
    assert "Morning run (30 min)" in say("briefing", session, conn)


def test_add_task_logs_created_event(conn, session, alex):
    say("add task Morning run 30m", session, conn)
    task = db.get_tasks_for_date(conn, alex, TODAY)[0]
    assert [e["event_type"] for e in db.get_task_history(conn, alex, task["task_id"])] == ["created"]


# ---------- cancel ----------

def test_cancel_task(conn, session, alex):
    say("add task Morning run 30m", session, conn)
    say("add task Stretching 15m", session, conn)
    say("tasks", session, conn)
    assert say("cancel 1", session, conn) == "Cancelled 'Morning run'. It stays in your history."
    # gone from the open list, but kept in history (nothing deleted)
    assert [t["title"] for t in db.get_tasks_for_date(conn, alex, TODAY)] == ["Stretching"]
    task_id = session.task_numbers[1]
    assert db.get_task(conn, alex, task_id)["status"] == "cancelled"
    events = [e["event_type"] for e in db.get_task_history(conn, alex, task_id)]
    assert events == ["created", "cancelled"]


def test_cannot_cancel_twice_or_complete_cancelled(conn, session):
    say("add task Morning run 30m", session, conn)
    say("tasks", session, conn)
    say("cancel 1", session, conn)
    assert say("cancel 1", session, conn) == "Task is already cancelled."
    assert say("done 1", session, conn) == "Task is already cancelled."


def test_cancel_bad_input(conn, session):
    say("add task Morning run", session, conn)
    assert "Say 'tasks' first" in say("cancel 1", session, conn)
    say("tasks", session, conn)
    assert "Try 'cancel 2'" in say("cancel", session, conn)
    assert "There's no task 9" in say("cancel 9", session, conn)


# ---------- defer now accepts weekdays too ----------

def test_defer_to_weekday(conn, session):
    say("add task Morning run 30m", session, conn)
    say("tasks", session, conn)
    assert "Friday, 20 November" in say("defer 1 conflict friday", session, conn)


# ---------- needs a signed-in user ----------

@pytest.mark.parametrize("typed", ["goals", "add goal X", "add task X", "cancel 1"])
def test_new_commands_need_identification(conn, alex, typed):
    s = Session(conn)
    assert "Who am I talking to?" in say(typed, s, conn)


def test_next_week_and_in_a_week_are_days():
    from app.parsing import parse_day
    assert parse_day("next week", "2026-11-24") == "2026-11-30"      # a Tuesday -> Monday
    assert parse_day("next week", "2026-11-30") == "2026-12-07"      # a Monday -> next Monday
    assert parse_day("in a week", "2026-11-24") == "2026-12-01"
