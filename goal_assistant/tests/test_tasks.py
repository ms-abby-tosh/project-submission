import pytest

from app import db


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def alex(conn):
    return db.add_user(conn, "Alex")


@pytest.fixture
def sarah(conn):
    return db.add_user(conn, "Sarah")


# ---- Creating and listing ----

def test_add_task_and_list_for_date(conn, alex):
    db.add_task(conn, alex, "Morning run", "2026-11-17", estimated_minutes=30)
    db.add_task(conn, alex, "Buy groceries", "2026-11-18")
    today = db.get_tasks_for_date(conn, alex, "2026-11-17")
    assert [t["title"] for t in today] == ["Morning run"]
    assert today[0]["estimated_minutes"] == 30
    assert today[0]["status"] == "pending"


def test_missing_estimate_is_allowed(conn, alex):
    # TA feedback: estimates can be missing; we store "unknown", not a guess.
    task_id = db.add_task(conn, alex, "Call the bank", "2026-11-17")
    task = db.get_tasks_for_date(conn, alex, "2026-11-17")[0]
    assert task["task_id"] == task_id
    assert task["estimated_minutes"] is None


def test_bad_date_rejected(conn, alex):
    with pytest.raises(ValueError):
        db.add_task(conn, alex, "Run", "next Tuesday")


def test_creating_task_logs_event(conn, alex):
    task_id = db.add_task(conn, alex, "Run", "2026-11-17")
    history = db.get_task_history(conn, alex, task_id)
    assert [e["event_type"] for e in history] == ["created"]


# ---- Completing ----

def test_complete_task(conn, alex):
    task_id = db.add_task(conn, alex, "Run", "2026-11-17", estimated_minutes=30)
    task = db.complete_task(conn, alex, task_id, actual_minutes=40)
    assert task["status"] == "completed"       # read back from the database
    assert task["actual_minutes"] == 40
    assert task["completed_at"] is not None
    events = [e["event_type"] for e in db.get_task_history(conn, alex, task_id)]
    assert events == ["created", "completed"]


def test_cannot_complete_twice(conn, alex):
    task_id = db.add_task(conn, alex, "Run", "2026-11-17")
    db.complete_task(conn, alex, task_id)
    with pytest.raises(ValueError):
        db.complete_task(conn, alex, task_id)


# ---- Deferring ----

def test_defer_task_records_reason_and_count(conn, alex):
    task_id = db.add_task(conn, alex, "Cover letter", "2026-11-17")
    task = db.defer_task(conn, alex, task_id, "2026-11-18", reason="time")
    assert task["status"] == "deferred"
    assert task["due_date"] == "2026-11-18"
    assert task["deferred_count"] == 1

    db.defer_task(conn, alex, task_id, "2026-11-20", reason="conflict")
    history = db.get_task_history(conn, alex, task_id)
    deferrals = [(e["reason"], e["details"]) for e in history
                 if e["event_type"] == "deferred"]
    assert deferrals == [
        ("time", "moved 2026-11-17 -> 2026-11-18"),
        ("conflict", "moved 2026-11-18 -> 2026-11-20"),
    ]


def test_deferred_task_shows_on_new_day(conn, alex):
    task_id = db.add_task(conn, alex, "Cover letter", "2026-11-17")
    db.defer_task(conn, alex, task_id, "2026-11-18", reason="priority")
    assert db.get_tasks_for_date(conn, alex, "2026-11-17") == []
    assert len(db.get_tasks_for_date(conn, alex, "2026-11-18")) == 1


def test_defer_needs_valid_reason(conn, alex):
    task_id = db.add_task(conn, alex, "Run", "2026-11-17")
    with pytest.raises(ValueError):
        db.defer_task(conn, alex, task_id, "2026-11-18", reason="lazy")


def test_defer_must_move_forward(conn, alex):
    task_id = db.add_task(conn, alex, "Run", "2026-11-17")
    with pytest.raises(ValueError):
        db.defer_task(conn, alex, task_id, "2026-11-16", reason="time")


# ---- Privacy: Alex can never touch Sarah's tasks ----

def test_cannot_see_other_users_tasks(conn, alex, sarah):
    db.add_task(conn, sarah, "Sarah's interview prep", "2026-11-17")
    assert db.get_tasks_for_date(conn, alex, "2026-11-17") == []


def test_cannot_complete_other_users_task(conn, alex, sarah):
    task_id = db.add_task(conn, sarah, "Sarah's task", "2026-11-17")
    with pytest.raises(LookupError):
        db.complete_task(conn, alex, task_id)
    # And Sarah's task is untouched:
    assert db.get_tasks_for_date(conn, sarah, "2026-11-17")[0]["status"] == "pending"


def test_cannot_defer_or_read_history_of_other_users_task(conn, alex, sarah):
    task_id = db.add_task(conn, sarah, "Sarah's task", "2026-11-17")
    with pytest.raises(LookupError):
        db.defer_task(conn, alex, task_id, "2026-11-18", reason="time")
    with pytest.raises(LookupError):
        db.get_task_history(conn, alex, task_id)


def test_cannot_attach_task_to_other_users_goal(conn, alex, sarah):
    sarah_goal = db.add_goal(conn, sarah, "Get a new job")
    with pytest.raises(LookupError):
        db.add_task(conn, alex, "Sneaky task", "2026-11-17", goal_id=sarah_goal)
