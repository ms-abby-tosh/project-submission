import sqlite3

import pytest

from app import db
from app.cli import handle
from app.session import Session

TODAY = "2026-11-17"
YESTERDAY = "2026-11-16"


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


def say(text, session, conn, today=TODAY):
    return handle(text, session, conn, today)


# ---------- Database ----------

def test_rating_must_be_1_to_5(conn, alex):
    with pytest.raises(ValueError):
        db.save_daily_review(conn, alex, TODAY, 6)
    with pytest.raises(sqlite3.IntegrityError):    # the database also refuses it
        conn.execute("INSERT INTO daily_reviews (user_id, review_date, rating, "
                     "completed_count, open_count, estimated_minutes, actual_minutes) "
                     "VALUES (?, ?, 0, 0, 0, 0, 0)", (alex, TODAY))


def test_snapshot_records_the_days_numbers(conn, alex):
    tasks = db.get_tasks_for_date(conn, alex, TODAY)
    db.complete_task(conn, alex, tasks[0]["task_id"], 40)    # est 30, actual 40
    db.complete_task(conn, alex, tasks[1]["task_id"])        # no actual -> not timed
    r = db.save_daily_review(conn, alex, TODAY, 4, "  good day  ")
    assert (r["rating"], r["note"]) == (4, "good day")
    assert (r["completed_count"], r["open_count"]) == (2, 1)
    assert (r["estimated_minutes"], r["actual_minutes"]) == (30, 40)


def test_snapshot_survives_later_changes(conn, alex):
    db.save_daily_review(conn, alex, TODAY, 3)
    open_task = db.get_tasks_for_date(conn, alex, TODAY)[0]
    db.defer_task(conn, alex, open_task["task_id"], "2026-11-18", "time")
    assert db.get_daily_review(conn, alex, TODAY)["open_count"] == 3   # unchanged


def test_one_review_per_user_per_day(conn, alex):
    db.save_daily_review(conn, alex, TODAY, 2)
    db.save_daily_review(conn, alex, TODAY, 4)
    rows = conn.execute("SELECT rating FROM daily_reviews WHERE user_id = ?",
                        (alex,)).fetchall()
    assert [r["rating"] for r in rows] == [4]


# ---------- CLI: rate ----------

def test_rate_saves_and_replies(conn, session, alex):
    assert say("rate 4", session, conn) == "Saved today's rating: 4/5. Thanks! Glad today went well."
    assert db.get_daily_review(conn, alex, TODAY)["rating"] == 4


def test_rate_with_note_keeps_capitals(conn, session, alex):
    reply = say("rate 3 Too many Meetings", session, conn)
    assert reply == 'Saved today\'s rating: 3/5. Note: "Too many Meetings". Thanks, noted.'


def test_low_rating_is_supportive_not_advice(conn, session):
    reply = say("rate 1", session, conn)
    assert "Rough days happen. If you'd like, we can keep tomorrow lighter." in reply
    for word in ["should", "lazy", "failed", "try harder", "must"]:
        assert word not in reply.lower()


def test_rerating_updates(conn, session):
    say("rate 2", session, conn)
    assert say("rate 4", session, conn).startswith("Updated today's rating to 4/5.")


@pytest.mark.parametrize("typed", ["rate", "rate 0", "rate 6", "rate four", "rate 4.5"])
def test_rate_bad_input(conn, session, typed):
    assert "Try 'rate 4'" in say(typed, session, conn)


# ---------- CLI: review asks for the rating ----------

def test_review_asks_for_rating(conn, session):
    assert "How did today feel, from 1 (rough) to 5 (great)?" in say("review", session, conn)


def test_review_shows_existing_rating(conn, session):
    say("rate 4", session, conn)
    reply = say("review", session, conn)
    assert "You rated today 4/5." in reply
    assert "How did today feel" not in reply


def test_review_asks_even_when_everything_done(conn, session):
    say("tasks", session, conn)
    for n in (1, 2, 3):
        say(f"done {n}", session, conn)
    reply = say("review", session, conn)
    assert "Everything is sorted" in reply and "How did today feel" in reply


# ---------- CLI: history ----------

def test_history_empty(conn, session):
    assert "No rated days yet" in say("history", session, conn)


def test_history_lists_days_newest_first_with_average(conn, session, alex):
    db.save_daily_review(conn, alex, YESTERDAY, 2, "long day")
    say("tasks", session, conn)
    say("done 1 40", session, conn)
    say("rate 4", session, conn)
    reply = say("history", session, conn)
    assert reply == (
        "Your last 2 rated days:\n"
        "  Tuesday, 17 November: 4/5, 1 done, 2 open, estimated 30 min vs actual 40 min\n"
        '  Monday, 16 November: 2/5, 0 done, 0 open - "long day"\n'
        "Average rating: 3.0/5."
    )


def test_history_shows_at_most_7_days(conn, alex, session):
    for day in range(1, 11):
        db.save_daily_review(conn, alex, f"2026-11-{day:02d}", 3)
    assert "Your last 7 rated days:" in say("history", session, conn)


@pytest.mark.parametrize("typed", ["rate 4", "history"])
def test_rating_commands_need_identification(conn, alex, typed):
    assert "Who am I talking to?" in say(typed, Session(conn), conn)
