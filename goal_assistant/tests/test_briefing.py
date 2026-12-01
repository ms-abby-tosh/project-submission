import pytest

from app import db
from app.briefing import build_briefing, fmt_minutes
from app.cli import handle
from app.session import Session

TODAY = "2026-11-17"        # a Tuesday
YESTERDAY = "2026-11-16"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    return db.add_user(conn, "Alex")


def brief(conn, user_id):
    return build_briefing(conn, user_id, "Alex", TODAY)


def test_fmt_minutes():
    assert fmt_minutes(30) == "30 min"
    assert fmt_minutes(240) == "4 h"
    assert fmt_minutes(95) == "1 h 35 min"


def test_empty_day(conn, alex):
    text = brief(conn, alex)
    assert "Good morning, Alex. Here's Tuesday, 17 November." in text
    assert "Nothing is scheduled for today." in text


def test_lists_tasks_and_total(conn, alex):
    db.add_task(conn, alex, "Morning run", TODAY, 30)
    db.add_task(conn, alex, "Stretching", TODAY, 15)
    text = brief(conn, alex)
    assert "You have 2 tasks today (about 45 min of 4 h available):" in text
    assert "1. Morning run (30 min)" in text
    assert "2. Stretching (15 min)" in text
    assert "Heads-up" not in text


def test_missing_estimate_is_mentioned(conn, alex):
    db.add_task(conn, alex, "Morning run", TODAY, 30)
    db.add_task(conn, alex, "Plan meals", TODAY)
    text = brief(conn, alex)
    assert "Plan meals (no estimate, 30 min guess)" in text
    assert "1 task has no estimate, so I counted 30 min as a guess." in text
    assert "about 1 h of 4 h available" in text      # 30 + 30 (guess)


def test_over_capacity_warning(conn, alex):
    db.set_daily_capacity(conn, alex, 60)
    db.add_task(conn, alex, "Big task", TODAY, 90)
    text = brief(conn, alex)
    assert "Heads-up: that's about 30 min more than your available time." in text


def test_carried_forward_task_is_marked(conn, alex):
    task = db.add_task(conn, alex, "Cover letter", YESTERDAY, 45)
    db.defer_task(conn, alex, task, TODAY, reason="time")
    assert "Cover letter (45 min) - carried forward (moved 1x)" in brief(conn, alex)


def test_overdue_tasks_listed_after_todays(conn, alex):
    db.add_task(conn, alex, "Morning run", TODAY, 30)
    db.add_task(conn, alex, "Return books", YESTERDAY, 15)
    text = brief(conn, alex)
    assert "From earlier days, still open" in text
    # numbering continues after today's tasks, matching 'tasks' and 'review'
    assert "2. Return books (15 min) - from Monday, 16 November" in text


def test_goals_listed(conn, alex):
    db.add_goal(conn, alex, "Run a 10K")
    assert "Working toward: Run a 10K." in brief(conn, alex)


def test_briefing_never_shows_other_users_data(conn, alex):
    sarah = db.add_user(conn, "Sarah")
    db.add_goal(conn, sarah, "Secret goal")
    db.add_task(conn, sarah, "Secret task", TODAY, 30)
    db.add_task(conn, sarah, "Secret overdue", YESTERDAY, 30)
    text = brief(conn, alex)
    assert "Secret" not in text


def test_tone_is_not_shaming(conn, alex):
    # Worst case: overloaded, deferred and overdue at once.
    db.set_daily_capacity(conn, alex, 30)
    t = db.add_task(conn, alex, "Cover letter", YESTERDAY, 45)
    db.defer_task(conn, alex, t, TODAY, reason="time")
    db.add_task(conn, alex, "Old task", "2026-11-10", 15)
    text = brief(conn, alex).lower()
    for word in ["failed", "lazy", "should have", "behind", "again", "missed"]:
        assert word not in text


# ---- The CLI "brain" ----

def test_cli_requires_identification(conn, alex):
    session = Session(conn)
    assert "Who am I talking to?" in handle("briefing", session, conn, TODAY)


def test_cli_flow(conn, alex):
    db.add_task(conn, alex, "Morning run", TODAY, 30)
    session = Session(conn)
    assert handle("This is alex", session, conn, TODAY).startswith("Hi Alex!")
    assert "Morning run" in handle("briefing", session, conn, TODAY)
    assert handle("bye", session, conn, TODAY) == "Bye! Session ended."
    assert "Who am I talking to?" in handle("briefing", session, conn, TODAY)


def test_cli_unknown_user_and_command(conn, alex):
    session = Session(conn)
    assert "don't know anyone called 'Bob'" in handle("this is Bob", session, conn, TODAY)
    session.switch_user("Alex")
    assert "didn't understand" in handle("dance", session, conn, TODAY)


# ---- Typo tolerance for "this is <name>" ----

@pytest.mark.parametrize("typed", [
    "this ia alex", "thsi is alex", "This Is ALEX", "thi is alex", "  this is   alex  ",
])
def test_identify_tolerates_phrase_typos(conn, alex, typed):
    session = Session(conn)
    assert handle(typed, session, conn, TODAY).startswith("Hi Alex!")


@pytest.mark.parametrize("typed", ["this was alex", "that is alex", "what is alex"])
def test_identify_rejects_different_phrases(conn, alex, typed):
    session = Session(conn)
    handle(typed, session, conn, TODAY)
    assert session.user_name is None        # nobody signed in


def test_name_typo_suggests_but_never_guesses(conn, alex):
    session = Session(conn)
    reply = handle("this is alx", session, conn, TODAY)
    assert "don't know anyone called 'alx'" in reply
    assert "Did you mean Alex? If so, say 'This is Alex'." in reply
    assert session.user_name is None        # NOT signed in as Alex


def test_no_suggestion_for_unrelated_name(conn, alex):
    session = Session(conn)
    reply = handle("this is Bob", session, conn, TODAY)
    assert "Did you mean" not in reply
