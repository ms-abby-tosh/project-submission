"""Weekly targets (Checkpoint 2.1 hierarchy; scored by the 4.1 planner)."""
import sqlite3

import pytest

from app import db
from app.briefing import build_briefing
from app.cli import handle
from app.session import Session
from app.weekly import days_left, week_bounds

TODAY = "2026-11-17"            # Tuesday. Week = Mon 16 to Sun 22 November.


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    uid = db.add_user(conn, "Alex")
    db.add_goal(conn, uid, "Run a 10K")
    db.add_goal(conn, uid, "Learn Spanish")
    return uid


@pytest.fixture
def session(conn, alex):
    s = Session(conn)
    s.switch_user("Alex")
    handle("goals", s, conn, TODAY)        # so 'goal 1' / 'goal 2' work
    return s


def say(text, session, conn, today=TODAY):
    return handle(text, session, conn, today)


def goal_id(conn, user, n):
    return db.get_goals(conn, user)[n - 1]["goal_id"]


def done_task(conn, user, goal, day, actual=None, estimate=None, title="Task"):
    tid = db.add_task(conn, user, title, day, estimate, goal_id=goal)
    db.complete_task(conn, user, tid, actual)
    return tid


# ---------- Week maths ----------

@pytest.mark.parametrize("today, monday, sunday, left", [
    ("2026-11-16", "2026-11-16", "2026-11-22", 7),   # Monday
    ("2026-11-17", "2026-11-16", "2026-11-22", 6),   # Tuesday
    ("2026-11-22", "2026-11-16", "2026-11-22", 1),   # Sunday
    ("2026-12-31", "2026-12-28", "2027-01-03", 4),   # week crosses the new year
])
def test_week_bounds_and_days_left(today, monday, sunday, left):
    assert week_bounds(today) == (monday, sunday)
    assert days_left(today) == left


# ---------- Database ----------

def test_one_target_per_goal_replaced(conn, alex):
    g = goal_id(conn, alex, 1)
    db.set_weekly_target(conn, alex, g, "times", 3)
    db.set_weekly_target(conn, alex, g, "minutes", 90)
    targets = db.get_weekly_targets(conn, alex)
    assert [(t["kind"], t["amount"]) for t in targets] == [("minutes", 90)]


@pytest.mark.parametrize("kind, amount", [("times", 0), ("times", 101),
                                          ("minutes", 10081), ("hours", 3)])
def test_bad_targets_rejected(conn, alex, kind, amount):
    with pytest.raises(ValueError):
        db.set_weekly_target(conn, alex, goal_id(conn, alex, 1), kind, amount)


def test_database_also_refuses_bad_kind(conn, alex):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO weekly_targets (user_id, goal_id, kind, amount) "
                     "VALUES (?, ?, 'hours', 3)", (alex, goal_id(conn, alex, 1)))


def test_progress_counts_only_this_weeks_completed_tasks_for_that_goal(conn, alex):
    run, spanish = goal_id(conn, alex, 1), goal_id(conn, alex, 2)
    done_task(conn, alex, run, "2026-11-16")                 # counts (Monday)
    done_task(conn, alex, run, "2026-11-22")                 # counts (Sunday)
    done_task(conn, alex, run, "2026-11-15")                 # last week: no
    done_task(conn, alex, spanish, "2026-11-17")             # other goal: no
    db.add_task(conn, alex, "Open run", TODAY, goal_id=run)  # not completed: no
    assert db.get_goal_progress(conn, alex, run, *week_bounds(TODAY)) == (2, 0)


def test_minutes_use_actual_then_estimate(conn, alex):
    spanish = goal_id(conn, alex, 2)
    done_task(conn, alex, spanish, TODAY, actual=25, estimate=20)   # 25 (actual)
    done_task(conn, alex, spanish, TODAY, estimate=15)              # 15 (estimate)
    done_task(conn, alex, spanish, TODAY)                           # 0 (neither)
    assert db.get_goal_progress(conn, alex, spanish, *week_bounds(TODAY))[1] == 40


# ---------- CLI: target ----------

def test_set_times_target(conn, session):
    assert say("target 1 3 times a week", session, conn) == \
        "Weekly target set: 'Run a 10K', 3 times a week. So far: 0 of 3 times this week."


def test_set_minutes_target_shows_progress_so_far(conn, session, alex):
    done_task(conn, alex, goal_id(conn, alex, 2), "2026-11-16", actual=20)
    assert say("target 2 60 min", session, conn) == \
        "Weekly target set: 'Learn Spanish', 1 h a week. So far: 20 min of 1 h this week."


@pytest.mark.parametrize("typed", ["target 1 3 x", "target 1 4 sessions per week",
                                   "target 1 2 TIMES"])
def test_target_word_variations(conn, session, typed):
    assert say(typed, session, conn).startswith("Weekly target set: 'Run a 10K'")


@pytest.mark.parametrize("typed", ["target", "target 1", "target one 3 times",
                                   "target 1 three times", "target 1 3 hours"])
def test_target_bad_input(conn, session, typed):
    assert "Try 'target 1 3 times'" in say(typed, session, conn)


def test_target_needs_goals_list_and_valid_number(conn, alex):
    s = Session(conn)
    s.switch_user("Alex")
    assert "Say 'goals' first" in say("target 1 3 times", s, conn)
    say("goals", s, conn)
    assert "There's no goal 9" in say("target 9 3 times", s, conn)


def test_target_off(conn, session):
    say("target 1 3 times", session, conn)
    assert say("target 1 off", session, conn) == "Removed the weekly target for 'Run a 10K'."
    assert say("target 1 off", session, conn) == "'Run a 10K' didn't have a weekly target."


# ---------- Where progress shows up ----------

def test_goals_list_shows_targets(conn, session):
    say("target 1 3 times", session, conn)
    assert say("goals", session, conn) == \
        "Your goals:\n  1. Run a 10K (target: 3 times a week)\n  2. Learn Spanish"


def test_week_command(conn, session, alex):
    say("target 1 3 times", session, conn)
    say("target 2 60 min", session, conn)
    spanish = goal_id(conn, alex, 2)
    done_task(conn, alex, goal_id(conn, alex, 1), "2026-11-16")
    done_task(conn, alex, spanish, "2026-11-16", actual=40)
    done_task(conn, alex, spanish, TODAY, actual=30)
    assert say("week", session, conn) == (
        "This week (Monday, 16 November to Sunday, 22 November):\n"
        "  Run a 10K: 1 of 3 times this week (2 times to go, 6 days left including today)\n"
        "  Learn Spanish: 1 h 10 min of 1 h this week - target reached"
    )


def test_week_with_no_targets(conn, session):
    assert "No weekly targets yet" in say("week", session, conn)


def test_briefing_shows_progress_next_to_goal(conn, session, alex):
    say("target 1 3 times", session, conn)
    text = build_briefing(conn, alex, "Alex", TODAY)
    assert "Working toward: Run a 10K (0 of 3 times this week), Learn Spanish." in text


def test_completing_a_task_moves_progress(conn, session, alex):
    say("target 1 3 times", session, conn)
    say("add task Morning run 30m goal 1", session, conn)
    say("tasks", session, conn)
    say("done 1", session, conn)
    assert "This week: Run a 10K 1 of 3 times this week." in say("review", session, conn)


def test_archived_goal_targets_are_hidden(conn, session, alex):
    say("target 1 3 times", session, conn)
    conn.execute("UPDATE goals SET status = 'archived' WHERE goal_id = ?",
                 (goal_id(conn, alex, 1),))
    conn.commit()
    assert "No weekly targets yet" in say("week", session, conn)


def test_progress_text_never_judges(conn, session):
    say("target 1 5 times", session, conn)
    for today in ("2026-11-17", "2026-11-22"):      # early in week, and last day with 0 done
        text = say("week", session, conn, today).lower()
        for word in ["behind", "failed", "only", "missed", "should", "lazy"]:
            assert word not in text


@pytest.mark.parametrize("typed", ["target 1 3 times", "week"])
def test_weekly_commands_need_identification(conn, alex, typed):
    assert "Who am I talking to?" in say(typed, Session(conn), conn)
