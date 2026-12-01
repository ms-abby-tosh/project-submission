"""Checkpoint 3.1 estimate rules, and TA 2.1 feedback on missing/inaccurate estimates."""
import pytest

from app import db
from app.briefing import build_briefing
from app.cli import handle
from app.estimates import Estimate, estimate_for
from app.session import Session

TODAY = "2026-11-17"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    return db.add_user(conn, "Alex")


def finish(conn, user, title, actuals):
    """Create and complete past tasks with these actual minutes."""
    for i, minutes in enumerate(actuals):
        tid = db.add_task(conn, user, title, f"2026-11-{i + 1:02d}")
        db.complete_task(conn, user, tid, minutes)


def est(conn, user, title, given=None):
    tid = db.add_task(conn, user, title, TODAY, given)
    return estimate_for(conn, user, db.get_task(conn, user, tid))


# ---- Missing estimate ----

def test_no_history_means_flagged_30_min_guess(conn, alex):
    assert est(conn, alex, "Call the bank") == Estimate(30, "guess")


def test_fewer_than_3_similar_still_a_guess(conn, alex):
    finish(conn, alex, "Morning run", [40, 50])
    assert est(conn, alex, "Morning run").source == "guess"


def test_3_similar_uses_median_of_actuals(conn, alex):
    finish(conn, alex, "Morning run", [40, 50, 200])      # median ignores the outlier
    assert est(conn, alex, "Morning run") == Estimate(50, "history", 3)


def test_title_match_ignores_capitals(conn, alex):
    finish(conn, alex, "morning RUN", [30, 30, 30])
    assert est(conn, alex, "Morning run").source == "history"


def test_only_most_recent_10_are_used(conn, alex):
    finish(conn, alex, "Run", [100] * 5 + [20] * 10)      # the 10 latest are 20
    assert est(conn, alex, "Run").minutes == 20


def test_unfinished_and_cancelled_tasks_are_ignored(conn, alex):
    finish(conn, alex, "Run", [30, 30])
    tid = db.add_task(conn, alex, "Run", "2026-11-10", 30)
    db.cancel_task(conn, alex, tid)
    assert est(conn, alex, "Run").source == "guess"        # still only 2 completed


# ---- User's own estimate ----

def test_user_estimate_is_used(conn, alex):
    assert est(conn, alex, "Run", 45) == Estimate(45, "user")


def test_close_estimate_has_no_note(conn, alex):
    finish(conn, alex, "Run", [40, 45, 50])                 # usual 45
    assert est(conn, alex, "Run", 40) == Estimate(40, "user")   # 11% off: fine


def test_far_off_estimate_keeps_user_number_but_notes_usual(conn, alex):
    finish(conn, alex, "Cover letter", [70, 75, 80])        # usual 75
    assert est(conn, alex, "Cover letter", 30) == Estimate(30, "user", 3, 75)


# ---- Privacy: history is per user ----

def test_other_users_history_is_never_used(conn, alex):
    sarah = db.add_user(conn, "Sarah")
    finish(conn, sarah, "Morning run", [90, 90, 90])
    assert est(conn, alex, "Morning run").source == "guess"


# ---- How it shows up ----

def test_briefing_shows_sources_and_totals(conn, alex):
    finish(conn, alex, "Morning run", [25, 30, 35])
    finish(conn, alex, "Cover letter", [70, 75, 80])
    db.add_task(conn, alex, "Morning run", TODAY)            # history: 30
    db.add_task(conn, alex, "Cover letter", TODAY, 30)       # user 30, usual 75
    db.add_task(conn, alex, "Call the bank", TODAY)          # guess: 30
    text = build_briefing(conn, alex, "Alex", TODAY)
    assert "1. Morning run (about 30 min, from 3 similar past tasks)" in text
    assert "2. Cover letter (30 min; usually about 1 h 15 min)" in text
    assert "3. Call the bank (no estimate, 30 min guess)" in text
    # total uses the realistic 75 min for the cover letter (same as the planner)
    assert "about 2 h 15 min of 4 h available" in text
    assert "1 task has no estimate, so I counted 30 min as a guess." in text


def test_two_guesses_wording(conn, alex):
    db.add_task(conn, alex, "A", TODAY)
    db.add_task(conn, alex, "B", TODAY)
    assert "2 tasks have no estimate, so I counted 30 min each as a guess." in \
        build_briefing(conn, alex, "Alex", TODAY)


def test_guesses_count_toward_capacity_warning(conn, alex):
    db.set_daily_capacity(conn, alex, 45)
    db.add_task(conn, alex, "Run", TODAY, 30)
    db.add_task(conn, alex, "Unknown", TODAY)                # +30 guess = 60 > 45
    assert "Heads-up: that's about 15 min more" in build_briefing(conn, alex, "Alex", TODAY)


def test_estimate_is_not_written_to_database(conn, alex):
    finish(conn, alex, "Run", [30, 30, 30])
    tid = db.add_task(conn, alex, "Run", TODAY)
    build_briefing(conn, alex, "Alex", TODAY)
    assert db.get_task(conn, alex, tid)["estimated_minutes"] is None


def test_tasks_and_review_show_same_estimate_text(conn, alex):
    finish(conn, alex, "Run", [30, 30, 30])
    db.add_task(conn, alex, "Run", TODAY)
    s = Session(conn)
    s.switch_user("Alex")
    for cmd in ("tasks", "review"):
        assert "Run (about 30 min, from 3 similar past tasks)" in handle(cmd, s, conn, TODAY)
