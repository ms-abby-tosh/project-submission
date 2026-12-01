import sqlite3

import pytest

from app import db


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def test_add_and_get_goal(conn):
    alex = db.add_user(conn, "Alex")
    db.add_goal(conn, alex, "Run a 10K", "Race in March")
    goals = db.get_goals(conn, alex)
    assert len(goals) == 1
    assert goals[0]["title"] == "Run a 10K"
    assert goals[0]["status"] == "active"


def test_users_only_see_their_own_goals(conn):
    alex = db.add_user(conn, "Alex")
    sarah = db.add_user(conn, "Sarah")
    db.add_goal(conn, alex, "Run a 10K")
    db.add_goal(conn, sarah, "Get a new job")

    alex_titles = [g["title"] for g in db.get_goals(conn, alex)]
    sarah_titles = [g["title"] for g in db.get_goals(conn, sarah)]

    assert alex_titles == ["Run a 10K"]
    assert sarah_titles == ["Get a new job"]


def test_goal_for_missing_user_rejected(conn):
    # user_id 999 does not exist, so the foreign key must block this.
    with pytest.raises(sqlite3.IntegrityError):
        db.add_goal(conn, 999, "Ghost goal")


def test_empty_goal_title_rejected(conn):
    alex = db.add_user(conn, "Alex")
    with pytest.raises(ValueError):
        db.add_goal(conn, alex, "  ")
