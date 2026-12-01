import pytest

from app import db
from app.cli import handle
from app.session import Session

TODAY = "2026-11-17"       # Tuesday
YESTERDAY = "2026-11-16"
TOMORROW = "2026-11-18"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    uid = db.add_user(conn, "Alex")
    db.add_task(conn, uid, "Morning run", TODAY, 30)
    db.add_task(conn, uid, "Stretching", TODAY, 15)
    db.add_task(conn, uid, "Plan meals", TODAY)
    return uid


@pytest.fixture
def session(conn, alex):
    s = Session(conn)
    s.switch_user("Alex")
    return s


def say(text, session, conn):
    return handle(text, session, conn, TODAY)


# ---- tasks / done ----

def test_tasks_lists_numbered(conn, session):
    reply = say("tasks", session, conn)
    assert "1. Morning run (30 min)" in reply
    assert "3. Plan meals (no estimate, 30 min guess)" in reply


def test_done_needs_a_list_first(conn, session):
    assert "Say 'tasks' first" in say("done 1", session, conn)


def test_done_marks_complete_with_minutes(conn, session, alex):
    say("tasks", session, conn)
    reply = say("done 1 40", session, conn)
    assert reply == "Done: 'Morning run' is marked complete. It took 40 min (estimated 30 min)."
    assert db.get_completed_for_date(conn, alex, TODAY)[0]["actual_minutes"] == 40


def test_numbers_stay_fixed_after_done(conn, session, alex):
    say("tasks", session, conn)
    say("done 1", session, conn)
    # Number 2 must still mean "Stretching", not shift to "Plan meals".
    assert "'Stretching'" in say("done 2", session, conn)


def test_done_twice_is_refused(conn, session):
    say("tasks", session, conn)
    say("done 1", session, conn)
    assert say("done 1", session, conn) == "Task is already completed."


@pytest.mark.parametrize("typed, expected", [
    ("done 9", "There's no task 9"),
    ("done two", "Please give the task number"),
    ("done 1 forty", "Minutes should be a number"),
    ("done 1 0", "more than 0"),
    ("done", "Try 'done 2'"),
])
def test_done_bad_input(conn, session, typed, expected):
    say("tasks", session, conn)
    assert expected in say(typed, session, conn)


# ---- defer ----

def test_defer_defaults_to_tomorrow(conn, session, alex):
    say("tasks", session, conn)
    reply = say("defer 3 time", session, conn)
    assert reply == "Moved 'Plan meals' to Wednesday, 18 November (reason: time)."
    assert [t["title"] for t in db.get_tasks_for_date(conn, alex, TOMORROW)] == ["Plan meals"]


def test_defer_to_specific_date(conn, session):
    say("tasks", session, conn)
    assert "Friday, 20 November" in say("defer 1 conflict 2026-11-20", session, conn)


@pytest.mark.parametrize("typed, expected", [
    ("defer 1 lazy", "Reason should be one of: time, priority, conflict, blocked, unclear, other"),
    ("defer 1 unspecified", "Reason should be one of"),   # reserved for 'carry'
    ("defer 1", "Try 'defer 3 time'"),
    ("defer 1 time someday", "Date should be 'tomorrow'"),
    ("defer 1 time 2026-11-01", "New date must be after"),
])
def test_defer_bad_input(conn, session, typed, expected):
    say("tasks", session, conn)
    assert expected in say(typed, session, conn)


def _defer_three_times(conn, alex, reasons):
    """Create a task and defer it with the given 3 reasons via the CLI path."""
    s = Session(conn)
    s.switch_user("Alex")
    task = db.add_task(conn, alex, "Cover letter", "2026-11-14", 45)
    db.defer_task(conn, alex, task, "2026-11-15", reasons[0])
    db.defer_task(conn, alex, task, TODAY, reasons[1])
    say("tasks", s, conn)
    return say(f"defer 4 {reasons[2]}", s, conn)


@pytest.mark.parametrize("reasons, expected", [
    # Checkpoint 2.1: suggestion matches the dominant reason
    (["time", "conflict", "time"], "mostly moved for lack of time. Would it help to split it"),
    (["priority", "priority", "time"], "lower its priority, or drop it for now?"),
    (["conflict", "conflict", "conflict"], "Would a different time slot work better?"),
    (["blocked", "time", "blocked"], "note what it's waiting for"),
    (["unclear", "unclear", "other"], "pick a first 10-minute step?"),     # 'other' ignored
    # Checkpoint 6.1: mixed reasons -> ask, don't guess
    (["time", "conflict", "priority"], "The reasons have varied, so rather than guess"),
    (["other", "other", "other"], "The reasons have varied"),            # nothing informative
])
def test_third_deferral_matches_suggestion_to_reasons(conn, alex, reasons, expected):
    reply = _defer_three_times(conn, alex, reasons)
    assert f"moved 3 times (reasons: {', '.join(reasons)})" in reply
    assert expected in reply
    assert "No pressure" in reply
    for word in ["lazy", "failed", "should have", "motivat"]:
        assert word not in reply.lower()


def test_new_reasons_accepted(conn, session, alex):
    say("tasks", session, conn)
    assert "(reason: blocked)" in say("defer 1 blocked", session, conn)
    assert "(reason: unclear)" in say("defer 2 unclear", session, conn)


def test_help_explains_reasons(conn, session):
    reply = say("help", session, conn)
    assert "unclear   not sure where to start" in reply
    assert "blocked   waiting on something or someone" in reply


def test_first_deferral_has_no_nudge(conn, session):
    say("tasks", session, conn)
    assert "Would it help" not in say("defer 1 time", session, conn)


# ---- review ----

def test_review_summary(conn, session):
    say("tasks", session, conn)
    say("done 1 40", session, conn)
    say("done 2 15", session, conn)
    reply = say("review", session, conn)
    assert "Evening review for Tuesday, 17 November, Alex." in reply
    assert "Completed today: Morning run, Stretching." in reply
    assert "estimated 45 min, actual 55 min" in reply
    assert "1. Plan meals (no estimate, 30 min guess)" in reply
    # review renumbers: 'done 1' now means Plan meals
    assert "'Plan meals'" in say("done 1", session, conn)


def test_review_includes_tasks_from_earlier_days(conn, session, alex):
    db.add_task(conn, alex, "Return books", YESTERDAY, 15)
    assert "4. Return books (15 min) - from Monday, 16 November" in say("review", session, conn)


def test_review_when_nothing_done(conn, session):
    assert "Nothing marked done yet today. That's fine" in say("review", session, conn)


def test_review_when_everything_done(conn, session):
    say("tasks", session, conn)
    for n in (1, 2, 3):
        say(f"done {n}", session, conn)
    assert "Everything is sorted for today." in say("review", session, conn)


# ---- carry ----

def test_carry_moves_open_tasks_to_tomorrow(conn, session, alex):
    say("tasks", session, conn)
    say("done 1", session, conn)
    assert say("carry", session, conn) == "Carried 2 tasks forward to Wednesday, 18 November."
    moved = db.get_tasks_for_date(conn, alex, TOMORROW)
    assert [t["title"] for t in moved] == ["Stretching", "Plan meals"]
    history = db.get_task_history(conn, alex, moved[0]["task_id"])
    assert history[-1]["reason"] == "unspecified"


def test_carry_more_than_3_needs_confirmation(conn, session, alex):
    db.add_task(conn, alex, "Fourth task", TODAY, 10)
    reply = say("carry", session, conn)
    assert "That would move 4 tasks" in reply and "carry yes" in reply
    assert db.get_tasks_for_date(conn, alex, TOMORROW) == []      # nothing moved yet
    assert "Carried 4 tasks" in say("carry yes", session, conn)


def test_carry_clears_old_numbers(conn, session):
    say("tasks", session, conn)
    say("carry", session, conn)
    assert "Say 'tasks' first" in say("done 1", session, conn)


# ---- Privacy ----

def test_switching_user_clears_task_numbers(conn, session, alex):
    db.add_user(conn, "Sarah")
    say("tasks", session, conn)                    # Alex's numbers
    say("this is Sarah", session, conn)
    assert "Say 'tasks' first" in say("done 1", session, conn)
    assert len(db.get_tasks_for_date(conn, alex, TODAY)) == 3   # Alex untouched


def test_carry_only_moves_own_tasks(conn, session, alex):
    sarah = db.add_user(conn, "Sarah")
    db.add_task(conn, sarah, "Sarah's task", TODAY, 30)
    say("carry", session, conn)
    assert len(db.get_tasks_for_date(conn, sarah, TODAY)) == 1   # still today


def test_review_never_shows_other_users_data(conn, session):
    sarah = db.add_user(conn, "Sarah")
    db.add_task(conn, sarah, "Secret task", TODAY, 30)
    t = db.add_task(conn, sarah, "Secret done", TODAY, 30)
    db.complete_task(conn, sarah, t)
    assert "Secret" not in say("review", session, conn)


# ---- dominant_reason on its own ----

from app.review import dominant_reason  # noqa: E402


@pytest.mark.parametrize("reasons, expected", [
    (["time", "time", "conflict"], "time"),
    (["time", "conflict"], None),                       # tie = mixed
    (["time", "conflict", "priority"], None),
    (["time", "other", "unspecified"], "time"),         # only informative ones count
    (["other", "unspecified"], None),
    ([], None),
])
def test_dominant_reason(reasons, expected):
    assert dominant_reason(reasons) == expected
