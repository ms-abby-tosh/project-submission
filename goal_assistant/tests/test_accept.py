"""Step 5c: accepting a plan (Checkpoint 4.1 / 6.1: nothing is written until the
user confirms; hard checks before any write; all-or-nothing; read-back)."""
import pytest

from app import db
from app.briefing import build_briefing
from app.cli import handle
from app.session import Session

TODAY = "2026-11-17"
TOMORROW = "2026-11-18"
DAY_AFTER = "2026-11-19"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    uid = db.add_user(conn, "Alex")
    db.set_daily_capacity(conn, uid, 100)            # budget 90
    return uid


@pytest.fixture
def session(conn, alex):
    s = Session(conn)
    s.switch_user("Alex")
    return s


def say(text, session, conn, today=TODAY):
    return handle(text, session, conn, today)


def snapshot(conn):
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1")]
            for t in ("tasks", "task_events", "daily_plans")}


def titles_on(conn, user, day):
    return [t["title"] for t in db.get_tasks_for_date(conn, user, day)]


# ---------- Only what was just shown can be accepted ----------

def test_accept_without_preview(conn, session):
    assert say("accept", session, conn) == "There's no plan waiting. Say 'plan tomorrow' first."


def test_any_other_command_discards_the_preview(conn, session, alex):
    db.add_task(conn, alex, "Run", TODAY, 30)
    say("plan tomorrow", session, conn)
    say("tasks", session, conn)                       # something else in between
    before = snapshot(conn)
    assert "There's no plan waiting" in say("accept", session, conn)
    assert snapshot(conn) == before


def test_switching_user_discards_the_preview(conn, session, alex):
    db.add_user(conn, "Sarah")
    db.add_task(conn, alex, "Run", TODAY, 30)
    say("plan tomorrow", session, conn)
    say("this is sarah", session, conn)
    assert "There's no plan waiting" in say("accept", session, conn)
    assert titles_on(conn, alex, TODAY) == ["Run"]


def test_accept_only_once(conn, session, alex):
    db.add_task(conn, alex, "Run", TODAY, 30)
    say("plan tomorrow", session, conn)
    say("accept", session, conn)
    assert "There's no plan waiting" in say("accept", session, conn)


def test_empty_plan_cannot_be_accepted(conn, session):
    say("plan tomorrow", session, conn)
    assert "There's no plan waiting" in say("accept", session, conn)


# ---------- What accepting does ----------

def test_accept_brings_moves_and_splits(conn, session, alex):
    run = db.add_task(conn, alex, "Run", TODAY, 30)               # leftover -> bring
    report = db.add_task(conn, alex, "Report", TOMORROW, 90)      # -> split 60 + 30
    extra = db.add_task(conn, alex, "Extra", TOMORROW, 20, priority="low")  # -> move
    say("plan tomorrow", session, conn)
    reply = say("accept", session, conn)
    assert reply == ("Saved your plan for Wednesday, 18 November: 2 tasks, 1 h 30 min of "
                     "1 h 30 min. 1 task moved and the rest of 1 split task to Thursday, "
                     "19 November. Say 'tasks tomorrow' to see it.")

    assert titles_on(conn, alex, TOMORROW) == ["Run", "Report"]
    assert titles_on(conn, alex, DAY_AFTER) == ["Extra", "Report (continued)"]
    assert db.get_task(conn, alex, report)["estimated_minutes"] == 60
    cont = db.get_tasks_for_date(conn, alex, DAY_AFTER)[1]
    assert cont["estimated_minutes"] == 30

    # Every change is in the history, with the right reasons (4.1: 'capacity').
    run_ev = db.get_task_history(conn, alex, run)[-1]
    assert (run_ev["event_type"], run_ev["reason"]) == ("deferred", "unspecified")
    extra_ev = db.get_task_history(conn, alex, extra)[-1]
    assert (extra_ev["event_type"], extra_ev["reason"]) == ("deferred", "capacity")
    split_ev = db.get_task_history(conn, alex, report)[-1]
    assert split_ev["event_type"] == "split"
    assert split_ev["details"] == f"60 min on {TOMORROW}, 30 min on {DAY_AFTER} (task {cont['task_id']})"


def test_continued_part_keeps_goal_priority_and_deadline(conn, session, alex):
    goal = db.add_goal(conn, alex, "Get a job")
    db.add_task(conn, alex, "Small", TOMORROW, 30, priority="high")   # planned first
    db.add_task(conn, alex, "Report", TOMORROW, 90, goal_id=goal,
                priority="high", deadline="2026-11-25")
    say("plan tomorrow", session, conn)
    say("accept", session, conn)
    cont = db.get_tasks_for_date(conn, alex, DAY_AFTER)[0]
    assert (cont["goal_id"], cont["priority"], cont["deadline"]) == (goal, "high", "2026-11-25")


def test_daily_plan_record(conn, session, alex):
    db.add_task(conn, alex, "Run", TODAY, 30)
    db.save_daily_review(conn, alex, TODAY, 2)                    # lighter day
    say("plan tomorrow", session, conn)
    say("accept", session, conn)
    p = db.get_daily_plan(conn, alex, TOMORROW)
    assert (p["capacity"], p["budget"], p["planned_minutes"], p["rating_used"]) == (100, 75, 30, 2)
    assert (p["planned_count"], p["moved_count"], p["split_count"]) == (1, 0, 0)


def test_replanning_replaces_the_record(conn, session, alex):
    db.add_task(conn, alex, "Run", TODAY, 30)
    say("plan tomorrow", session, conn)
    say("accept", session, conn)
    db.add_task(conn, alex, "Stretch", TOMORROW, 15)
    say("plan tomorrow", session, conn)
    say("accept", session, conn)
    rows = conn.execute("SELECT planned_minutes FROM daily_plans").fetchall()
    assert [r[0] for r in rows] == [45]


def test_left_task_is_mentioned_and_untouched(conn, session, alex):
    tax = db.add_task(conn, alex, "Tax form", TODAY, 30, deadline=TODAY)
    db.add_task(conn, alex, "Run", TOMORROW, 30)
    say("plan tomorrow", session, conn)
    reply = say("accept", session, conn)
    assert "'Tax form' is still waiting for your decision" in reply
    assert db.get_task(conn, alex, tax)["due_date"] == TODAY


def test_morning_briefing_mentions_accepted_plan(conn, session, alex):
    db.add_task(conn, alex, "Run", TODAY, 30)
    say("plan tomorrow", session, conn)
    say("accept", session, conn)
    assert "You planned this day last night: 30 min of 1 h 30 min." in \
        build_briefing(conn, alex, "Alex", TOMORROW)


def test_old_numbers_are_cleared_after_accept(conn, session, alex):
    db.add_task(conn, alex, "Run", TODAY, 30)
    say("tasks", session, conn)
    say("plan tomorrow", session, conn)
    say("accept", session, conn)
    assert "Say 'tasks' first" in say("done 1", session, conn)


# ---------- Safety: freshness, hard checks, all-or-nothing ----------

def test_changes_since_preview_are_caught(conn, session, alex):
    db.add_task(conn, alex, "Run", TODAY, 30)
    say("plan tomorrow", session, conn)
    db.add_task(conn, alex, "New task", TOMORROW, 80)    # changed behind the preview
    before = snapshot(conn)
    reply = say("accept", session, conn)
    assert reply.startswith("Things changed since the preview, so I didn't save it.")
    assert snapshot(conn) == before


def test_hard_check_failure_saves_nothing(conn, session, alex, monkeypatch):
    db.add_task(conn, alex, "Run", TODAY, 30)
    say("plan tomorrow", session, conn)
    monkeypatch.setattr("app.planner.check_plan", lambda plan: ["pretend problem"])
    before = snapshot(conn)
    assert say("accept", session, conn) == \
        "I found a problem with this plan, so nothing was saved: pretend problem."
    assert snapshot(conn) == before


def test_apply_plan_is_all_or_nothing(conn, alex):
    ok = db.add_task(conn, alex, "Fine", TODAY, 30)
    due = db.add_task(conn, alex, "Due tomorrow", TOMORROW, 30, deadline=TOMORROW)
    before = snapshot(conn)
    ops = [
        {"action": "bring", "task_id": ok, "minutes": 30, "later_minutes": 0, "new_date": None},
        # this one is illegal (past the deadline), so the WHOLE plan must roll back
        {"action": "move", "task_id": due, "minutes": 0, "later_minutes": 0, "new_date": DAY_AFTER},
    ]
    summary = dict(capacity=100, budget=90, planned_minutes=30, rating_used=None,
                   planned_count=1, moved_count=1, split_count=0)
    with pytest.raises(db.DeadlineError):
        db.apply_plan(conn, alex, TOMORROW, ops, summary)
    assert snapshot(conn) == before                        # "Fine" was NOT moved either


def test_apply_plan_refuses_other_users_tasks(conn, alex):
    sarah = db.add_user(conn, "Sarah")
    theirs = db.add_task(conn, sarah, "Sarah's", TODAY, 30)
    before = snapshot(conn)
    with pytest.raises(LookupError):
        db.apply_plan(conn, alex, TOMORROW, [
            {"action": "bring", "task_id": theirs, "minutes": 30, "later_minutes": 0,
             "new_date": None}], dict(capacity=100, budget=90, planned_minutes=30,
                                      rating_used=None, planned_count=1, moved_count=0,
                                      split_count=0))
    assert snapshot(conn) == before


def test_accepted_plan_passes_hard_checks_for_seed_users(conn):
    from datetime import date
    from app.seed import seed
    seed(conn, date.fromisoformat(TODAY))
    for name in ("Alex", "Sarah", "Michael"):
        s = Session(conn)
        s.switch_user(name)
        say("plan tomorrow", s, conn)
        assert say("accept", s, conn).startswith("Saved your plan for")
        assert db.get_daily_plan(conn, s.current_user_id(), TOMORROW) is not None
