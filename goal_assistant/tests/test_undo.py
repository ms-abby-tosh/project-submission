"""Checkpoint 6.1: "Every action is logged as a TaskEvent, so it can be undone"."""

import contextlib
import io
from datetime import date

import pytest

from app import db
from app.cli import handle
from app.coach import CodeCoach
from app.seed import seed
from app.session import Session
from app.tot_fakes import CodePlanner, CodeReviewer

TODAY = "2026-11-24"
TOMORROW = "2026-11-25"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(c, date.fromisoformat(TODAY))
    return c


def as_user(conn, name):
    s = Session(conn)
    handle(f"this is {name}", s, conn, TODAY)
    return s


def snapshot(conn):
    return [tuple(r) for r in conn.execute("SELECT * FROM tasks ORDER BY task_id")]


def first_task(conn, name, title):
    return conn.execute("SELECT t.* FROM tasks t JOIN users u USING (user_id) WHERE "
                        "u.name = ? AND t.title = ?", (name, title)).fetchone()


@pytest.mark.parametrize("command", ["done 1", "defer 1 time tomorrow", "cancel 1",
                                     "add task Buy stamps tomorrow 10m"])
def test_undo_puts_a_single_change_back_exactly(conn, command):
    s = as_user(conn, "Alex")
    handle("tasks", s, conn, TODAY)
    before = snapshot(conn)
    out = handle(command, s, conn, TODAY)
    assert snapshot(conn) != before, out
    reply = handle("undo", s, conn, TODAY)
    assert reply.startswith("Undone: ")
    after = snapshot(conn)
    if command.startswith("add"):                    # the added task is cancelled, not erased
        assert after[:-1] == before and after[-1][7] == "cancelled"
    else:
        assert after == before


def test_undo_reverts_a_whole_accepted_plan(conn):
    s = as_user(conn, "Sarah")
    before = snapshot(conn)
    handle("plan tomorrow", s, conn, TODAY,
           planning=lambda: (CodePlanner(), CodeReviewer(), CodeCoach()))
    assert handle("accept", s, conn, TODAY).startswith("Saved")
    sid = db.get_user_by_name(conn, "Sarah")["user_id"]
    assert db.get_daily_plan(conn, sid, TOMORROW) is not None
    reply = handle("undo", s, conn, TODAY)
    assert reply.startswith("Undid the plan: ")
    restored = [r for r in snapshot(conn) if r[0] <= before[-1][0]]
    assert restored == before                         # every task as it was
    assert db.get_daily_plan(conn, sid, TOMORROW) is None
    assert conn.execute("SELECT COUNT(*) FROM tot_interventions").fetchone()[0] == 0


def test_undo_twice_goes_one_step_further_back(conn):
    s = as_user(conn, "Alex")
    handle("tasks", s, conn, TODAY)
    start = snapshot(conn)
    handle("done 1", s, conn, TODAY)
    handle("tasks", s, conn, TODAY)
    handle("done 1", s, conn, TODAY)
    handle("undo", s, conn, TODAY)
    handle("undo", s, conn, TODAY)
    assert snapshot(conn) == start
    third = handle("undo", s, conn, TODAY)          # seeded history is in the past: never touched
    assert "Morning run' is open again" not in third
    events = conn.execute("SELECT COUNT(*) FROM task_events WHERE event_type = 'undone'"
                          ).fetchone()[0]
    assert events == 3                                # recorded, never erased


def test_undo_refuses_when_the_task_changed_since(conn):
    s = as_user(conn, "Alex")
    handle("tasks", s, conn, TODAY)
    handle("defer 1 time tomorrow", s, conn, TODAY)
    t = conn.execute("SELECT task_id FROM task_events ORDER BY event_id DESC LIMIT 1").fetchone()[0]
    # The task changed in a way the deferral didn't do (moved again, outside the log).
    conn.execute("UPDATE tasks SET due_date = '2026-11-28' WHERE task_id = ?", (t,))
    conn.commit()
    before = snapshot(conn)
    reply = handle("undo", s, conn, TODAY)
    assert reply.startswith("I couldn't undo that, so nothing was changed")
    assert snapshot(conn) == before


@pytest.mark.isolation
def test_undo_only_ever_touches_your_own_changes(conn):
    sarah = as_user(conn, "Sarah")
    handle("tasks", sarah, conn, TODAY)
    handle("done 1", sarah, conn, TODAY)              # Sarah's latest change
    alex = as_user(conn, "Alex")
    before = snapshot(conn)
    reply = handle("undo", alex, conn, TODAY)         # Alex's undo
    sarah_rows = [r for r in snapshot(conn)
                  if r[1] == db.get_user_by_name(conn, "Sarah")["user_id"]]
    assert sarah_rows == [r for r in before if r[1] == sarah_rows[0][1]]
    assert "Write cover letter" not in reply and "Update CV" not in reply


def test_nothing_to_undo(conn):
    uid = db.add_user(conn, "Newbie")
    s = Session(conn)
    s.switch_user("Newbie")
    assert handle("undo", s, conn, TODAY) == "There's nothing to undo from the last 24 hours."


def test_undo_is_in_help(conn):
    assert "undo" in handle("help", as_user(conn, "Alex"), conn, TODAY)


def test_a_plan_undo_that_fails_halfway_changes_nothing(conn):
    """All or nothing: if one event of the plan can't be reversed, the ones
    already reversed in the same undo are rolled back too."""
    s = as_user(conn, "Sarah")
    handle("plan tomorrow", s, conn, TODAY,
           planning=lambda: (CodePlanner(), CodeReviewer(), CodeCoach()))
    handle("accept", s, conn, TODAY)
    sid = db.get_user_by_name(conn, "Sarah")["user_id"]
    batch = conn.execute("SELECT batch FROM task_events WHERE user_id = ? AND batch IS NOT NULL "
                         "ORDER BY event_id DESC LIMIT 1", (sid,)).fetchone()[0]
    events = conn.execute("SELECT * FROM task_events WHERE batch = ? ORDER BY event_id",
                          (batch,)).fetchall()
    assert len(events) >= 2
    # Break the OLDEST event of the plan (undo reverses newest first, so the
    # newer ones are reversed before the failure is found).
    oldest = events[0]
    conn.execute("UPDATE tasks SET due_date = '2026-12-01', priority = 'high', "
                 "estimated_minutes = 999 WHERE task_id = ?", (oldest["task_id"],))
    conn.commit()
    before = snapshot(conn)
    reply = handle("undo", s, conn, TODAY)
    assert reply.startswith("I couldn't undo that, so nothing was changed")
    assert snapshot(conn) == before
    assert conn.execute("SELECT COUNT(*) FROM task_events WHERE event_type = 'undone'"
                        ).fetchone()[0] == 0


def test_changes_older_than_24_hours_are_not_undone(conn):
    s = as_user(conn, "Alex")
    handle("tasks", s, conn, TODAY)
    handle("done 1", s, conn, TODAY)
    conn.execute("UPDATE task_events SET created_at = datetime('now', '-25 hours')")
    conn.commit()
    before = snapshot(conn)
    assert handle("undo", s, conn, TODAY) == "There's nothing to undo from the last 24 hours."
    assert snapshot(conn) == before
