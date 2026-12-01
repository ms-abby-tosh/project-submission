"""Checkpoint 1.1 / Milestone 7: briefing and review at each user's own time and
time zone, without a prompt; notices carry only a name (household privacy)."""

import contextlib
import io
from datetime import date, datetime, timezone

import pytest

from app import db
from app.cli import handle
from app.scheduler import due_notices, take_waiting, user_today
from app.seed import seed
from app.session import Session

TODAY = "2026-11-24"


def utc(h, m=0, day=24):
    return datetime(2026, 11, day, h, m, tzinfo=timezone.utc)


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(c, date.fromisoformat(TODAY))
    return c


def uid(conn, name):
    return db.get_user_by_name(conn, name)["user_id"]


def test_defaults_are_0730_2100_utc(conn):
    u = db.get_user(conn, uid(conn, "Alex"))
    assert (u["briefing_time"], u["review_time"], u["timezone"]) == ("07:30", "21:00", "UTC")


def test_each_user_gets_their_notice_at_their_own_local_time(conn):
    db.set_schedule(conn, uid(conn, "Alex"), timezone="America/New_York")   # UTC-5
    db.set_schedule(conn, uid(conn, "Sarah"), timezone="Europe/London",
                    briefing_time="07:00")                                   # UTC+0
    assert [n.name for n in due_notices(conn, utc(6, 59))] == []
    at7 = due_notices(conn, utc(7, 0))
    assert [(n.name, n.kind) for n in at7] == [("Sarah", "briefing")]
    at730 = due_notices(conn, utc(7, 30))
    assert [(n.name, n.kind) for n in at730] == [("Michael", "briefing")]    # UTC default
    at1230 = due_notices(conn, utc(12, 30))                                   # 07:30 in NY
    assert [(n.name, n.kind) for n in at1230] == [("Alex", "briefing")]


def test_a_notice_is_posted_once_a_day(conn):
    assert len(due_notices(conn, utc(7, 31))) == 3
    assert due_notices(conn, utc(7, 45)) == []
    assert len(due_notices(conn, utc(7, 31, day=25))) == 3        # next day again


def test_stale_notices_are_not_posted_late(conn):
    assert [n.kind for n in due_notices(conn, utc(22, 0))] == ["review"] * 3   # no briefing


def test_review_notices_at_review_time(conn):
    db.set_schedule(conn, uid(conn, "Michael"), review_time="20:15")
    assert [(n.name, n.kind) for n in due_notices(conn, utc(20, 15))] == [("Michael", "review")]


@pytest.mark.isolation
def test_a_notice_names_the_person_and_nothing_else(conn):
    for n in due_notices(conn, utc(7, 30)):
        assert n.text == (f"{n.name}, your morning briefing is ready. "
                          f"Say 'this is {n.name}' to see it.")


def test_identifying_shows_the_waiting_briefing_without_another_command(conn):
    due_notices(conn, utc(7, 30))
    s = Session(conn)
    out = handle("this is Sarah", s, conn, TODAY)
    assert out.startswith("Hi Sarah!\n\nGood morning, Sarah.")
    assert "Write cover letter" in out and s.task_numbers           # numbered, like 'briefing'
    assert handle("this is Sarah", s, conn, TODAY) == \
        "Hi Sarah! Say 'briefing' for today's summary."              # shown once


@pytest.mark.isolation
def test_one_persons_waiting_briefing_is_never_shown_to_another(conn):
    due_notices(conn, utc(7, 30))
    s = Session(conn)
    out = handle("this is Alex", s, conn, TODAY)
    assert "Sarah" not in out and "cover letter" not in out
    assert take_waiting(conn, uid(conn, "Sarah"), TODAY) == ["briefing"]    # still hers


def test_today_follows_the_users_time_zone(conn):
    a = uid(conn, "Alex")
    db.set_schedule(conn, a, timezone="Pacific/Auckland")             # UTC+13 in November
    assert user_today(conn, a, utc(12, 0)) == "2026-11-25"
    assert user_today(conn, uid(conn, "Sarah"), utc(12, 0)) == "2026-11-24"


@pytest.mark.parametrize("cmd, expect", [
    ("schedule", "Your schedule: morning briefing at 07:30, evening review at 21:00, "
                 "time zone UTC."),
    ("schedule briefing 06:45", "morning briefing at 06:45"),
    ("schedule review 22:00", "evening review at 22:00"),
    ("timezone Europe/Paris", "time zone Europe/Paris"),
    ("schedule briefing 7am", "Times are 24-hour HH:MM"),
    ("timezone Mars/Olympus", "I don't know the time zone 'Mars/Olympus'"),
])
def test_schedule_commands(conn, cmd, expect):
    s = Session(conn)
    handle("this is Alex", s, conn, TODAY)
    assert expect in handle(cmd, s, conn, TODAY)
