import sqlite3

import pytest

from app import db


@pytest.fixture
def conn():
    # ":memory:" = a throwaway database that lives only while the test runs.
    c = db.connect(":memory:")
    yield c
    c.close()


def test_add_and_list_users(conn):
    alex_id = db.add_user(conn, "Alex")
    sarah_id = db.add_user(conn, "Sarah")
    names = [row["name"] for row in db.list_users(conn)]
    assert names == ["Alex", "Sarah"]
    assert alex_id != sarah_id


def test_duplicate_name_rejected(conn):
    db.add_user(conn, "Alex")
    with pytest.raises(sqlite3.IntegrityError):
        db.add_user(conn, "Alex")


def test_empty_name_rejected(conn):
    with pytest.raises(ValueError):
        db.add_user(conn, "   ")
