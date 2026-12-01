"""Checkpoint 2.1 goal hierarchy: goal > objective > milestone > weekly target > task."""

import contextlib
import io
from datetime import date

import pytest

from app import db
from app.cli import handle
from app.seed import seed
from app.session import Session

TODAY = "2026-11-24"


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


def say(conn, s, text):
    return handle(text, s, conn, TODAY)


def test_sarahs_demo_tree(conn):
    s = as_user(conn, "Sarah")
    say(conn, s, "goals")
    out = say(conn, s, "goal 1")
    assert out.splitlines()[0].startswith("Goal 1: Get a new job (weekly target: 5 times")
    assert "  Objective 1: Strong application materials" in out
    assert "    Milestone 1: CV and cover letter ready (by Wednesday, 25 November), 0 of 2 tasks done" in out
    assert "  Objective 2: Interview ready" in out
    assert "    Milestone 2: First interview done" in out


def test_build_a_tree_and_link_tasks(conn):
    s = as_user(conn, "Alex")
    say(conn, s, "goals")
    assert say(conn, s, "add objective 1 Build endurance").startswith(
        "Added objective 'Build endurance' to 'Run a 10K'")
    say(conn, s, "goal 1")
    assert say(conn, s, "add milestone 1 Run 5K without stopping by friday") == \
        "Added milestone 'Run 5K without stopping', by Friday, 27 November."
    say(conn, s, "goal 1")
    out = say(conn, s, "add task Long run tomorrow 40m milestone 1")
    assert "toward 'Run a 10K', milestone 'Run 5K without stopping'" in out
    assert "0 of 1 task done" in say(conn, s, "goal 1")
    say(conn, s, "tasks tomorrow")
    say(conn, s, "done 1 40")
    assert "Run 5K without stopping (by Friday, 27 November), done" in say(conn, s, "goal 1")


def test_progress_is_counted_and_cancelled_tasks_dont_count(conn):
    sid = db.get_user_by_name(conn, "Sarah")["user_id"]
    m = conn.execute("SELECT milestone_id FROM milestones WHERE user_id = ? ORDER BY "
                     "milestone_id LIMIT 1", (sid,)).fetchone()[0]
    assert db.milestone_progress(conn, sid, m) == (0, 2)
    cv = conn.execute("SELECT task_id FROM tasks WHERE user_id = ? AND title = 'Update CV'",
                      (sid,)).fetchone()[0]
    db.cancel_task(conn, sid, cv)
    assert db.milestone_progress(conn, sid, m) == (0, 1)


def test_numbers_must_come_from_the_list_shown(conn):
    s = as_user(conn, "Alex")
    assert "Say 'goal N' first" in say(conn, s, "add milestone 1 Something")
    say(conn, s, "goals")
    say(conn, s, "goal 1")
    assert "There's no objective 7" in say(conn, s, "add milestone 7 Something")


@pytest.mark.isolation
def test_another_users_objective_or_milestone_looks_missing(conn):
    sarah = db.get_user_by_name(conn, "Sarah")["user_id"]
    alex = db.get_user_by_name(conn, "Alex")["user_id"]
    obj = conn.execute("SELECT objective_id FROM objectives WHERE user_id = ?", (sarah,)
                       ).fetchone()[0]
    ms = conn.execute("SELECT milestone_id FROM milestones WHERE user_id = ?", (sarah,)
                      ).fetchone()[0]
    for fn, arg in ((db.get_objective, obj), (db.get_milestone, ms)):
        with pytest.raises(db.CrossUserError):
            fn(conn, alex, arg)
    with pytest.raises(db.CrossUserError):
        db.add_milestone(conn, alex, obj, "Sneaky")
    with pytest.raises(LookupError):
        db.add_objective(conn, alex, db.get_goals(conn, sarah)[0]["goal_id"], "Sneaky")
    assert db.get_objectives(conn, alex, db.get_goals(conn, sarah)[0]["goal_id"]) == []


@pytest.mark.isolation
def test_numbers_are_forgotten_when_someone_else_says_hi(conn):
    s = as_user(conn, "Sarah")
    say(conn, s, "goals")
    say(conn, s, "goal 1")
    handle("this is Alex", s, conn, TODAY)
    assert s.objective_numbers == {} and s.milestone_numbers == {}
    assert "Say 'goal N' first" in say(conn, s, "add task X tomorrow milestone 1")


def test_add_task_milestone_option_is_parsed():
    from app.parsing import parse_add_task
    p = parse_add_task("Long run tomorrow 40m milestone 2".split(), TODAY)
    assert (p.title, p.minutes, p.milestone) == ("Long run", 40, 2)
