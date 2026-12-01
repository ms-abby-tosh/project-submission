"""The deterministic evening planner (Checkpoint 4.1), preview only (step 5b)."""
import pytest

from app import db
from app.cli import handle
from app.planner import check_plan, make_plan, plan_text
from app.session import Session

TODAY = "2026-11-17"            # Tuesday
TOMORROW = "2026-11-18"         # the plan day
DAY_AFTER = "2026-11-19"
YESTERDAY = "2026-11-16"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    uid = db.add_user(conn, "Alex")
    db.set_daily_capacity(conn, uid, 100)       # budget 90 normally, 75 when lighter
    return uid


def add(conn, user, title, minutes, day=TOMORROW, **kw):
    return db.add_task(conn, user, title, day, minutes, **kw)


def plan(conn, user):
    return make_plan(conn, user, TODAY)


def actions(p):
    return [(d.task["title"], d.action, d.minutes) for d in p.decisions]


# ---------- Budget ----------

def test_budget_is_90_percent(conn, alex):
    assert plan(conn, alex).budget == 90


@pytest.mark.parametrize("rating, budget", [(1, 75), (2, 75), (3, 90), (5, 90)])
def test_low_rating_makes_tomorrow_lighter(conn, alex, rating, budget):
    db.save_daily_review(conn, alex, TODAY, rating)
    p = plan(conn, alex)
    assert p.budget == budget
    assert p.lighter == (rating <= 2)


def test_lighter_day_is_explained(conn, alex):
    add(conn, alex, "Run", 30)
    db.save_daily_review(conn, alex, TODAY, 2)
    assert "Today was rated 2/5, so I planned a lighter day." in plan_text(plan(conn, alex))


# ---------- What gets considered ----------

def test_candidates_are_tomorrow_today_and_older_open_tasks(conn, alex):
    add(conn, alex, "Tomorrow task", 10)
    add(conn, alex, "Today leftover", 10, day=TODAY)
    add(conn, alex, "Old leftover", 10, day=YESTERDAY)
    add(conn, alex, "Next week", 10, day="2026-11-24")                  # not yet
    done = add(conn, alex, "Done today", 10, day=TODAY)
    db.complete_task(conn, alex, done)                                  # finished
    gone = add(conn, alex, "Cancelled", 10)
    db.cancel_task(conn, alex, gone)                                    # cancelled
    titles = sorted(d.task["title"] for d in plan(conn, alex).decisions)
    assert titles == ["Old leftover", "Today leftover", "Tomorrow task"]


def test_keep_versus_bring(conn, alex):
    add(conn, alex, "Already tomorrow", 10)
    add(conn, alex, "From today", 10, day=TODAY)
    p = plan(conn, alex)
    assert {d.task["title"]: d.action for d in p.decisions} == \
        {"Already tomorrow": "keep", "From today": "bring"}
    assert "From today (10 min) - from today" in plan_text(p)


# ---------- Ordering (4.1) ----------

def test_order_deadline_then_repeat_deferred_then_priority_then_oldest(conn, alex):
    add(conn, alex, "Low", 5, priority="low")
    add(conn, alex, "Normal newer", 5)
    add(conn, alex, "Normal older", 5, day=YESTERDAY)
    add(conn, alex, "High", 5, priority="high")
    repeat = add(conn, alex, "Moved twice", 5, day="2026-11-10")
    db.defer_task(conn, alex, repeat, "2026-11-12", "time")
    db.defer_task(conn, alex, repeat, TOMORROW, "conflict")
    add(conn, alex, "Deadline Friday", 5, deadline="2026-11-20")
    add(conn, alex, "Deadline tomorrow", 5, deadline=TOMORROW)
    add(conn, alex, "Deadline next month", 5, deadline="2026-12-20", priority="low")
    order = [d.task["title"] for d in plan(conn, alex).decisions]
    assert order == ["Deadline tomorrow", "Deadline Friday", "Moved twice", "High",
                     "Normal older", "Normal newer", "Low", "Deadline next month"]


# ---------- Durations ----------

def test_uses_corrected_duration_from_history(conn, alex):
    for i, actual in enumerate([70, 75, 80]):
        tid = add(conn, alex, "Cover letter", 30, day=f"2026-11-0{i + 1}")
        db.complete_task(conn, alex, tid, actual)
    add(conn, alex, "Cover letter", 30)
    d = plan(conn, alex).decisions[0]
    assert d.minutes == 75
    assert "Cover letter (1 h 15 min, your usual; you estimated 30 min)" in plan_text(plan(conn, alex))


def test_missing_estimate_counts_as_30_min_guess(conn, alex):
    add(conn, alex, "Unknown", None)
    p = plan(conn, alex)
    assert p.planned_minutes == 30
    assert "Includes 1 guessed estimate of 30 min." in plan_text(p)


# ---------- Fitting into the budget ----------

def test_everything_fits(conn, alex):
    add(conn, alex, "A", 40)
    add(conn, alex, "B", 50)
    p = plan(conn, alex)
    assert actions(p) == [("A", "keep", 40), ("B", "keep", 50)]
    assert p.planned_minutes == 90 and not p.over_budget


def test_split_big_task_into_room_left_in_15_min_steps(conn, alex):
    add(conn, alex, "Small", 38)                     # room left: 52
    add(conn, alex, "Report", 90)
    d = plan(conn, alex).decisions[1]
    assert (d.action, d.minutes, d.later_minutes, d.new_date) == ("split", 45, 45, DAY_AFTER)
    assert "Report: 45 min tomorrow, 45 min on Thursday, 19 November" in plan_text(plan(conn, alex))


def test_no_split_when_room_under_30(conn, alex):
    add(conn, alex, "Small", 65)                     # room left: 25
    add(conn, alex, "Report", 90)
    d = plan(conn, alex).decisions[1]
    assert (d.action, d.new_date) == ("move", DAY_AFTER)


def test_no_split_when_leftover_part_would_be_under_30(conn, alex):
    # The case found in manual testing: 75 min task, 60 min of room ->
    # 60 + 15 would leave a fragment, so the whole task moves instead.
    add(conn, alex, "Small", 30)                     # room left: 60
    add(conn, alex, "Cover letter", 75)
    d = plan(conn, alex).decisions[1]
    assert (d.action, d.minutes, d.new_date) == ("move", 0, DAY_AFTER)


def test_check_plan_catches_tiny_split_part(conn, alex):
    add(conn, alex, "Small", 38)
    add(conn, alex, "Report", 90)
    p = plan(conn, alex)
    p.decisions[1].minutes, p.decisions[1].later_minutes = 75, 15
    assert "a part of 'Report' is under 30 min" in check_plan(p)


def test_no_split_for_tasks_under_an_hour(conn, alex):
    add(conn, alex, "Small", 50)                     # room left: 40
    add(conn, alex, "Medium", 45)
    assert plan(conn, alex).decisions[1].action == "move"


def test_low_priority_is_what_moves(conn, alex):
    add(conn, alex, "Optional", 40, priority="low")
    add(conn, alex, "Important", 80, priority="high")
    assert actions(plan(conn, alex)) == [("Important", "keep", 80), ("Optional", "move", 0)]


# ---------- Deadlines (4.1 hard check) ----------

def test_task_due_tomorrow_is_kept_even_over_budget(conn, alex):
    add(conn, alex, "Normal", 60)
    add(conn, alex, "Due tomorrow", 60, deadline=TOMORROW)
    p = plan(conn, alex)
    assert actions(p) == [("Due tomorrow", "keep", 60), ("Normal", "split", 30)]
    add(conn, alex, "Also due tomorrow", 45, deadline=TOMORROW)
    p = plan(conn, alex)
    assert p.over_budget and check_plan(p) == []
    assert "over the budget because of tasks due by tomorrow" in plan_text(p)


def test_today_deadline_leftover_is_left_for_the_user(conn, alex):
    add(conn, alex, "Tax form", 30, day=TODAY, deadline=TODAY)
    p = plan(conn, alex)
    assert actions(p) == [("Tax form", "leave", 0)]
    assert "its deadline has been reached, so I left it for you to decide" in plan_text(p)


def test_deadline_day_after_tomorrow_can_still_move_there(conn, alex):
    add(conn, alex, "Big", 90)
    add(conn, alex, "Due Thursday", 30, deadline=DAY_AFTER)   # sorted first, fits
    add(conn, alex, "Due Thursday too", 45, deadline=DAY_AFTER)
    p = plan(conn, alex)
    assert check_plan(p) == []


# ---------- Hard checks catch damaged plans ----------

def test_check_plan_catches_bad_split(conn, alex):
    add(conn, alex, "Small", 38)
    add(conn, alex, "Report", 90)
    p = plan(conn, alex)
    p.decisions[1].later_minutes = 10              # parts no longer add up
    assert "split parts of 'Report' don't add up" in check_plan(p)


def test_check_plan_catches_move_past_deadline(conn, alex):
    add(conn, alex, "Small", 80)
    add(conn, alex, "Due Thursday", 60, deadline=DAY_AFTER)
    p = plan(conn, alex)
    move = next(d for d in p.decisions if d.task["title"] == "Small")
    move.action, move.minutes, move.new_date = "move", 0, "2026-11-25"
    due = next(d for d in p.decisions if d.task["title"] == "Due Thursday")
    due.action, due.minutes, due.new_date = "move", 0, "2026-11-25"
    assert check_plan(p) == ["'Due Thursday' would be moved past its deadline"]


def test_check_plan_catches_over_budget_without_reason(conn, alex):
    add(conn, alex, "A", 60)
    add(conn, alex, "B", 60)
    p = plan(conn, alex)
    p.decisions[1].action, p.decisions[1].minutes = "keep", 60     # force it in
    assert check_plan(p) == ["over budget without a deadline reason"]


# ---------- Weekly targets (inform only) ----------

def test_target_with_nothing_planned_is_mentioned(conn, alex):
    run = db.add_goal(conn, alex, "Run a 10K")
    db.set_weekly_target(conn, alex, run, "times", 3)
    add(conn, alex, "Unrelated", 10)
    assert ("Run a 10K: 3 times to go this week, and nothing planned for "
            "Wednesday, 18 November. Want to add something?") in plan_text(plan(conn, alex))


def test_target_with_task_planned_is_not_mentioned(conn, alex):
    run = db.add_goal(conn, alex, "Run a 10K")
    db.set_weekly_target(conn, alex, run, "times", 3)
    add(conn, alex, "Run", 30, goal_id=run)
    assert "Run a 10K:" not in plan_text(plan(conn, alex))


# ---------- The command ----------

@pytest.fixture
def session(conn, alex):
    s = Session(conn)
    s.switch_user("Alex")
    return s


def snapshot(conn):
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t}")]
            for t in ("tasks", "task_events", "daily_reviews", "weekly_targets")}


def test_plan_tomorrow_is_a_preview_and_changes_nothing(conn, session, alex):
    add(conn, alex, "Big", 90)
    add(conn, alex, "Leftover", 40, day=TODAY)
    before = snapshot(conn)
    reply = handle("plan tomorrow", session, conn, TODAY)
    assert reply.startswith("Plan for Wednesday, 18 November (budget 1 h 30 min: "
                            "90% of your 1 h 40 min, leaving a buffer):")
    assert reply.endswith("Nothing is saved yet. Say 'accept' to save this plan, "
                          "or anything else to leave things as they are.")
    assert snapshot(conn) == before


def test_nothing_to_plan(conn, session):
    assert handle("plan", session, conn, TODAY).startswith(
        "Nothing to plan for Wednesday, 18 November.")


def test_plan_needs_identification(conn, alex):
    assert "Who am I talking to?" in handle("plan tomorrow", Session(conn), conn, TODAY)


def test_plan_text_never_judges(conn, alex):
    db.save_daily_review(conn, alex, TODAY, 1)
    t = add(conn, alex, "Moved a lot", 120, day="2026-11-10")
    for d in ("2026-11-12", "2026-11-14", TODAY):
        db.defer_task(conn, alex, t, d, "time")
    add(conn, alex, "Tax", 30, day=TODAY, deadline=TODAY)
    text = plan_text(plan(conn, alex)).lower()
    for word in ["lazy", "failed", "should have", "behind", "missed", "again"]:
        assert word not in text
