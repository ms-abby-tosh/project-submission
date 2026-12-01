"""Security log and alerts (Checkpoint 6.1 runtime monitoring)."""
import pytest

from app import db, security
from app.cli import handle
from app.session import Session

TODAY = "2026-11-17"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def world(conn):
    alex = db.add_user(conn, "Alex")
    sarah = db.add_user(conn, "Sarah")
    db.add_task(conn, alex, "Alex run", TODAY, 30)
    sarah_task = db.add_task(conn, sarah, "Sarah secret", TODAY, 30)
    sarah_goal = db.add_goal(conn, sarah, "Sarah goal")
    return {"alex": alex, "sarah": sarah, "sarah_task": sarah_task, "sarah_goal": sarah_goal}


def say(text, session, conn):
    return handle(text, session, conn, TODAY)


def logged(conn):
    return [(r["kind"], r["user_id"], r["command"])
            for r in conn.execute("SELECT * FROM security_log ORDER BY log_id")]


def alex_session(conn):
    s = Session(conn)
    s.switch_user("Alex")
    return s


# ---------- What gets logged ----------

def test_command_without_user_is_logged(conn, world):
    say("tasks", Session(conn), conn)
    assert logged(conn) == [("no_user", None, "tasks")]


def test_unknown_name_is_logged(conn, world):
    say("this is Bob", Session(conn), conn)
    assert logged(conn) == [("unknown_name", None, "this is Bob")]


def test_rejected_input_is_logged_with_reason(conn, world):
    s = alex_session(conn)
    say("tasks", s, conn)
    say("defer 1 lazy", s, conn)
    row = conn.execute("SELECT * FROM security_log").fetchone()
    assert (row["kind"], row["user_id"]) == ("rejected", world["alex"])
    assert row["detail"].startswith("Reason should be one of")


def test_not_found_is_logged(conn, world):
    s = alex_session(conn)
    s.task_numbers = {1: 99999}                      # a task that doesn't exist at all
    say("done 1", s, conn)
    assert logged(conn) == [("not_found", world["alex"], "done 1")]


def test_not_understood_is_logged(conn, world):
    say("dance", alex_session(conn), conn)
    assert logged(conn) == [("not_understood", world["alex"], "dance")]


def test_normal_use_logs_nothing(conn, world):
    s = alex_session(conn)
    for cmd in ("briefing", "tasks", "done 1 30", "review", "rate 4", "plan tomorrow", "week"):
        say(cmd, s, conn)
    assert logged(conn) == []


def test_long_commands_are_shortened(conn, world):
    say("x" * 500, alex_session(conn), conn)
    assert len(logged(conn)[0][2]) == security.MAX_COMMAND_CHARS + 3


# ---------- Cross-user attempts (the Milestone 4 risk, simulated) ----------

def test_cross_user_attempt_looks_like_not_found_but_is_logged_as_alert(conn, world):
    s = alex_session(conn)
    s.task_numbers = {1: world["sarah_task"]}        # e.g. a confused LLM picks Sarah's ID
    reply_cross = say("done 1", s, conn)
    s.task_numbers = {1: 99999}
    reply_missing = say("done 1", s, conn)
    assert reply_cross == reply_missing == "Task not found."      # no hint for the user
    kinds = [k for k, _, _ in logged(conn)]
    assert kinds == ["cross_user", "not_found"]
    row = conn.execute("SELECT detail FROM security_log WHERE kind = 'cross_user'").fetchone()
    assert row["detail"] == f"tasks {world['sarah_task']} belongs to another user"
    # and Sarah's task is untouched
    assert db.get_task(conn, world["sarah"], world["sarah_task"])["status"] == "pending"


def test_cross_user_goal_attempt_is_an_alert(conn, world):
    s = alex_session(conn)
    s.goal_numbers = {1: world["sarah_goal"]}
    assert say("add task Peek goal 1", s, conn) == "Goal not found."
    assert [k for k, _, _ in logged(conn)] == ["cross_user"]


def test_db_layer_raises_cross_user_error_only_for_other_users_records(conn, world):
    with pytest.raises(db.CrossUserError):
        db.get_task(conn, world["alex"], world["sarah_task"])
    with pytest.raises(LookupError) as e:
        db.get_task(conn, world["alex"], 99999)
    assert not isinstance(e.value, db.CrossUserError)


# ---------- Alerts and the developer report ----------

def add_log(conn, kind, minutes_ago, user_id=None):
    conn.execute("INSERT INTO security_log (created_at, user_id, kind) "
                 "VALUES (datetime('now', ?), ?, ?)", (f"-{minutes_ago} minutes", user_id, kind))
    conn.commit()


def test_cross_user_event_raises_isolation_alert(conn, world):
    s = alex_session(conn)
    s.task_numbers = {1: world["sarah_task"]}
    say("done 1", s, conn)
    found = security.alerts(conn)
    assert len(found) == 1 and found[0].startswith("ISOLATION ALERT")
    assert "session user Alex" in found[0]


def test_unknown_name_spike_alert(conn, world):
    for m in (9, 7, 5, 3, 1):                         # 5 within 10 minutes
        add_log(conn, "unknown_name", m)
    assert any(a.startswith("SPIKE") and "5 unknown names" in a for a in security.alerts(conn))


def test_no_spike_when_spread_out(conn, world):
    for m in (60, 45, 30, 15, 1):                     # 5 unknown names, but over an hour
        add_log(conn, "unknown_name", m)
    assert not any(a.startswith("SPIKE") for a in security.alerts(conn))


def test_no_spike_with_only_4(conn, world):
    for m in (4, 3, 2, 1):                            # 4 within 10 minutes: below 5
        add_log(conn, "unknown_name", m)
    assert not any(a.startswith("SPIKE") for a in security.alerts(conn))


def test_old_events_are_outside_the_window(conn, world):
    add_log(conn, "rejected", 60 * 24 * 10)           # 10 days ago
    add_log(conn, "rejected", 5)
    assert security.counts(conn, days=7)["rejected"] == 1


def test_report_shows_counts_alerts_and_latest(conn, world):
    s = alex_session(conn)
    say("dance", s, conn)
    s.task_numbers = {1: world["sarah_task"]}
    say("done 1", s, conn)
    text = security.report(conn)
    assert text.startswith("Security log, last 7 days (developer view, not for household users)")
    assert "Cross-user attempts (isolation alerts)   1" in text
    assert "Not understood                           1" in text
    assert "ISOLATION ALERT" in text
    assert '"done 1" - tasks' in text and '"dance"' in text


def test_report_with_nothing_logged(conn, world):
    assert "Alerts:\n  none" in security.report(conn)


def test_household_users_cannot_read_the_log(conn, world):
    s = alex_session(conn)
    for cmd in ("security", "security report", "show log", "history all"):
        assert "Sorry, I didn't understand" in say(cmd, s, conn)
