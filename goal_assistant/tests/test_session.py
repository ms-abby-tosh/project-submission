import pytest

from app import db
from app.session import NoActiveUser, Session


class FakeClock:
    """A clock we control by hand, so tests don't wait 10 real minutes."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, minutes):
        self.now += minutes * 60


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.add_user(c, "Alex")
    db.add_user(c, "Sarah")
    yield c
    c.close()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def session(conn, clock):
    return Session(conn, clock=clock)


# ---- Identifying ----

def test_no_user_until_someone_identifies(session):
    with pytest.raises(NoActiveUser):
        session.current_user_id()


def test_switch_user(conn, session):
    assert session.switch_user("Alex") == "Alex"
    assert session.current_user_id() == db.get_user_by_name(conn, "Alex")["user_id"]


def test_name_is_case_insensitive(session):
    assert session.switch_user("  alex ") == "Alex"


def test_unknown_name_logs_out_previous_user(session):
    session.switch_user("Alex")
    with pytest.raises(LookupError):
        session.switch_user("Bob")
    # Alex must NOT still be active: we don't know who is talking now.
    with pytest.raises(NoActiveUser):
        session.current_user_id()


def test_end_session(session):
    session.switch_user("Alex")
    session.end()
    with pytest.raises(NoActiveUser):
        session.current_user_id()


# ---- Timeout ----

def test_times_out_after_10_minutes(session, clock):
    session.switch_user("Alex")
    clock.advance(11)
    with pytest.raises(NoActiveUser):
        session.current_user_id()


def test_activity_resets_the_timer(session, clock):
    session.switch_user("Alex")
    clock.advance(9)
    session.current_user_id()   # activity at minute 9
    clock.advance(9)            # minute 18, but only 9 since last activity
    session.current_user_id()   # still active


def test_stays_logged_out_after_timeout(session, clock):
    session.switch_user("Alex")
    clock.advance(11)
    with pytest.raises(NoActiveUser):
        session.current_user_id()
    clock.now = 0               # even if the clock went "back", Alex is gone
    with pytest.raises(NoActiveUser):
        session.current_user_id()


# ---- Short-term memory ----

def test_switching_user_clears_short_term_memory(session):
    session.switch_user("Alex")
    session.remember("Alex mentioned his knee hurts")
    session.switch_user("Sarah")
    assert session.short_term == []


def test_timeout_clears_short_term_memory(session, clock):
    session.switch_user("Alex")
    session.remember("private note")
    clock.advance(11)
    with pytest.raises(NoActiveUser):
        session.current_user_id()
    assert session.short_term == []


def test_cannot_remember_without_a_user(session):
    with pytest.raises(NoActiveUser):
        session.remember("note")


# ---- Session + database together: privacy end to end ----

def test_session_controls_whose_tasks_you_see(conn, session):
    alex = db.get_user_by_name(conn, "Alex")["user_id"]
    sarah = db.get_user_by_name(conn, "Sarah")["user_id"]
    db.add_task(conn, alex, "Alex's run", "2026-11-17")
    db.add_task(conn, sarah, "Sarah's interview prep", "2026-11-17")

    session.switch_user("Alex")
    titles = [t["title"] for t in
              db.get_tasks_for_date(conn, session.current_user_id(), "2026-11-17")]
    assert titles == ["Alex's run"]

    session.switch_user("Sarah")
    titles = [t["title"] for t in
              db.get_tasks_for_date(conn, session.current_user_id(), "2026-11-17")]
    assert titles == ["Sarah's interview prep"]
