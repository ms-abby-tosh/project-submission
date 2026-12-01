"""Milestone 2 step 5a: priority, deadlines (4.1 hard check), future days, migration."""
import sqlite3

import pytest

from app import db
from app.cli import handle
from app.parsing import ParseError, ParsedTask, parse_add_task
from app.session import Session

TODAY = "2026-11-17"        # Tuesday
TOMORROW = "2026-11-18"
FRIDAY = "2026-11-20"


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


# ---------- Parsing ----------

@pytest.mark.parametrize("typed, expected", [
    ("Tax form tomorrow 30m by friday",
     ParsedTask("Tax form", TOMORROW, 30, None, FRIDAY, "normal")),
    ("Tax form due 2026-11-30 priority high",
     ParsedTask("Tax form", TODAY, None, None, "2026-11-30", "high")),
    ("Read book priority low 20m",
     ParsedTask("Read book", TODAY, 20, None, None, "low")),
    ("Stand by me",                      # 'by me' isn't a date, so it stays in the title
     ParsedTask("Stand by me", TODAY, None, None, None, "normal")),
])
def test_parse_deadline_and_priority(typed, expected):
    assert parse_add_task(typed.split(), TODAY) == expected


def test_parse_deadline_before_planned_day_rejected():
    with pytest.raises(ParseError, match="deadline is before"):
        parse_add_task("Tax form friday by tomorrow".split(), TODAY)


# ---------- Database ----------

def test_defaults(conn, alex):
    t = db.get_task(conn, alex, db.add_task(conn, alex, "Run", TODAY))
    assert (t["priority"], t["deadline"]) == ("normal", None)


def test_bad_priority_rejected_by_code_and_database(conn, alex):
    with pytest.raises(ValueError):
        db.add_task(conn, alex, "Run", TODAY, priority="urgent")
    db.add_task(conn, alex, "Run", TODAY)           # a row for the database to refuse
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE tasks SET priority = 'urgent'")


def test_priority_change_is_logged(conn, alex):
    tid = db.add_task(conn, alex, "Run", TODAY)
    db.set_priority(conn, alex, tid, "low")
    last = db.get_task_history(conn, alex, tid)[-1]
    assert (last["event_type"], last["details"]) == ("updated", "priority normal -> low")


def test_deadline_change_is_logged(conn, alex):
    tid = db.add_task(conn, alex, "Tax form", TODAY)
    db.set_deadline(conn, alex, tid, FRIDAY)
    db.set_deadline(conn, alex, tid, None)
    details = [e["details"] for e in db.get_task_history(conn, alex, tid)
               if e["event_type"] == "updated"]
    assert details == [f"deadline none -> {FRIDAY}", f"deadline {FRIDAY} -> none"]


def test_cannot_defer_past_deadline(conn, alex):
    tid = db.add_task(conn, alex, "Tax form", TODAY, deadline=TOMORROW)
    db.defer_task(conn, alex, tid, TOMORROW, "time")          # up to the deadline: fine
    with pytest.raises(db.DeadlineError):
        db.defer_task(conn, alex, tid, FRIDAY, "time")        # past it: refused
    assert db.get_task(conn, alex, tid)["due_date"] == TOMORROW


def test_deadline_already_passed_does_not_trap_the_task(conn, alex):
    tid = db.add_task(conn, alex, "Old form", "2026-11-10", deadline="2026-11-10")
    db.set_deadline(conn, alex, tid, "2026-11-10")
    # moving it from the 10th to the 12th crosses the deadline -> refused...
    with pytest.raises(db.DeadlineError):
        db.defer_task(conn, alex, tid, "2026-11-12", "time")
    # ...but once its planned day is already past the deadline, it can move on
    conn.execute("UPDATE tasks SET due_date = '2026-11-11' WHERE task_id = ?", (tid,))
    conn.commit()
    db.defer_task(conn, alex, tid, TOMORROW, "time")


# ---------- CLI ----------

def test_add_task_repeats_deadline_and_priority(conn, session):
    assert say("add task Tax form tomorrow 30m by friday priority high", session, conn) == (
        "Added 'Tax form' for Wednesday, 18 November (30 min), "
        "deadline Friday, 20 November, high priority. Say 'tasks' to see your list.")


def test_task_lines_show_deadline_and_priority(conn, session):
    say("add task Tax form 30m by friday priority high", session, conn)
    say("add task Read book 20m priority low", session, conn)
    reply = say("tasks", session, conn)
    assert "1. Tax form (30 min) - deadline Friday, 20 November - high priority" in reply
    assert "2. Read book (20 min) - low priority" in reply


def test_priority_command(conn, session):
    say("add task Read book", session, conn)
    say("tasks", session, conn)
    assert say("priority 1 low", session, conn) == "'Read book' is now low priority."
    assert "Try 'priority 2 high'" in say("priority 1 urgent", session, conn)


def test_deadline_command(conn, session):
    say("add task Tax form", session, conn)
    say("tasks", session, conn)
    assert say("deadline 1 friday", session, conn) == \
        "'Tax form' now has a deadline of Friday, 20 November."
    assert say("deadline 1 off", session, conn) == "Removed the deadline from 'Tax form'."
    assert "Deadline should be" in say("deadline 1 someday", session, conn)
    assert "Try 'deadline 2 friday'" in say("deadline 1", session, conn)


def test_defer_past_deadline_explains(conn, session):
    say("add task Tax form by tomorrow", session, conn)
    say("tasks", session, conn)
    reply = say("defer 1 time friday", session, conn)
    assert "has a deadline of Wednesday, 18 November, so I didn't move it past that" in reply


def test_carry_leaves_deadline_tasks_and_says_why(conn, session, alex):
    say("add task Tax form 30m by today", session, conn)
    say("add task Read book 20m", session, conn)
    reply = say("carry", session, conn)
    assert "Carried 1 task forward to Wednesday, 18 November." in reply
    assert "I left 'Tax form' where it is: its deadline is Tuesday, 17 November." in reply
    assert [t["title"] for t in db.get_tasks_for_date(conn, alex, TODAY)] == ["Tax form"]


def test_tasks_for_another_day(conn, session):
    say("add task Long run saturday 90m", session, conn)
    assert say("tasks saturday", session, conn) == \
        "Open tasks for Saturday, 21 November:\n  1. Long run (1 h 30 min)"
    assert say("tasks tomorrow", session, conn) == "Nothing planned for Wednesday, 18 November."
    # numbers now refer to Saturday's list
    say("tasks saturday", session, conn)
    assert "'Long run'" in say("done 1", session, conn)


def test_tasks_bad_day(conn, session):
    assert "Try 'tasks', 'tasks tomorrow'" in say("tasks someday", session, conn)


# ---------- Migration: an old database is upgraded without losing data ----------

OLD_SCHEMA = """
CREATE TABLE users (user_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    daily_capacity_minutes INTEGER NOT NULL DEFAULT 240,
    created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE goals (goal_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
    title TEXT NOT NULL, description TEXT, status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE tasks (task_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
    goal_id INTEGER, title TEXT NOT NULL, due_date TEXT NOT NULL,
    estimated_minutes INTEGER, actual_minutes INTEGER,
    status TEXT NOT NULL DEFAULT 'pending', deferred_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')), completed_at TEXT);
CREATE TABLE task_events (event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('created','completed','deferred','cancelled')),
    reason TEXT, details TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')));
INSERT INTO users (name) VALUES ('Alex');
INSERT INTO tasks (user_id, title, due_date, estimated_minutes) VALUES (1, 'Old task', '2026-11-17', 30);
INSERT INTO task_events (task_id, user_id, event_type) VALUES (1, 1, 'created');
"""


def test_migration_upgrades_old_database(tmp_path):
    path = str(tmp_path / "old.db")
    raw = sqlite3.connect(path)
    raw.executescript(OLD_SCHEMA)
    raw.close()

    conn = db.connect(path)                                   # migration runs here
    task = db.get_task(conn, 1, 1)
    assert (task["title"], task["priority"], task["deadline"]) == ("Old task", "normal", None)
    assert [e["event_type"] for e in db.get_task_history(conn, 1, 1)] == ["created"]
    db.set_priority(conn, 1, 1, "high")                       # new event type now allowed
    assert db.get_task_history(conn, 1, 1)[-1]["event_type"] == "updated"
    conn.close()

    conn = db.connect(path)                                   # running it again is harmless
    assert len(db.get_task_history(conn, 1, 1)) == 2
    conn.close()


@pytest.mark.parametrize("typed", ["task", "task tomorrow", "Task saturday"])
def test_task_singular_works_like_tasks(conn, session, typed):
    say("add task Long run saturday 90m", session, conn)
    plural_form = typed.replace("task", "tasks").replace("Task", "tasks")
    assert say(typed, session, conn) == say(plural_form, session, conn)
