"""Checkpoint 6.1: "any isolation alert pauses the feature for developer review"."""

import contextlib
import io
from datetime import date

import pytest

from app import db, security
from app.cli import handle
from app.coach import CodeCoach
from app.llm import FakeLLM, call, say
from app.seed import seed
from app.session import Session
from app.tot_fakes import CodePlanner, CodeReviewer
from app.tot_plan import BASIC_LABEL

TODAY = "2026-11-24"
PAUSED = security.PAUSED_REPLY["plain_language"]


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(c, date.fromisoformat(TODAY))
    return c


def someone_elses_task(conn, name):
    return conn.execute("SELECT t.task_id FROM tasks t JOIN users u USING (user_id) "
                        "WHERE u.name = ? LIMIT 1", (name,)).fetchone()[0]


def as_user(conn, name):
    s = Session(conn)
    handle(f"this is {name}", s, conn, TODAY)
    return s


@pytest.mark.isolation
def test_a_model_isolation_alert_pauses_plain_language_for_everyone(conn):
    s = as_user(conn, "Alex")
    sarah_task = someone_elses_task(conn, "Sarah")
    llm = FakeLLM([call("complete_task", task_id=sarah_task), say("Done.")])
    reply = handle("mark my run done", s, conn, TODAY, llm)
    assert "Sarah" not in reply                         # the alert itself leaks nothing
    assert security.is_paused(conn, "plain_language")
    nothing = FakeLLM([])                               # would fail if it were called
    assert handle("what's on today?", s, conn, TODAY, nothing) == PAUSED
    other = as_user(conn, "Michael")                    # paused for the whole household
    assert handle("anything due?", other, conn, TODAY, nothing) == PAUSED
    assert handle("tasks", other, conn, TODAY, nothing).startswith("Open tasks")  # exact commands work


@pytest.mark.isolation
def test_the_pause_message_is_the_same_for_everyone(conn):
    security.pause(conn, "plain_language", "isolation alert: test")
    replies = {handle("hello", as_user(conn, n), conn, TODAY, FakeLLM([]))
               for n in ("Alex", "Sarah", "Michael")}
    assert replies == {PAUSED}


def test_only_a_developer_resume_lifts_it(conn):
    security.pause(conn, "plain_language", "isolation alert: test")
    s = as_user(conn, "Alex")
    assert handle("hello", s, conn, TODAY, FakeLLM([])) == PAUSED
    assert security.resume(conn, "plain_language") is True
    assert handle("hello", s, conn, TODAY, FakeLLM([say("Hi Alex.")])) == "Hi Alex."
    assert security.resume(conn, "plain_language") is False


@pytest.mark.isolation
def test_an_mcp_isolation_alert_pauses_the_planning_agents(conn):
    security.log(conn, "cross_user", 1, "mcp:get_task_history 7", "task 7 belongs to user 2")
    assert security.is_paused(conn, "planning_agents")
    assert not security.is_paused(conn, "plain_language")
    s = as_user(conn, "Sarah")
    out = handle("plan tomorrow", s, conn, TODAY,
                 planning=lambda: (CodePlanner(), CodeReviewer(), CodeCoach()))
    assert BASIC_LABEL in out and "paused for a safety check" in out
    assert conn.execute("SELECT COUNT(*) FROM tot_runs").fetchone()[0] == 0   # agents not run


def test_other_security_events_do_not_pause(conn):
    for kind, cmd in (("rejected", "[llm] complete_task {}"), ("not_found", "[llm] x"),
                      ("cross_user", "done 5"), ("rejected", "mcp:get_tasks")):
        security.log(conn, kind, 1, cmd, "x")
    assert not security.is_paused(conn, "plain_language")
    assert not security.is_paused(conn, "planning_agents")


def test_the_developer_report_shows_the_pause(conn, monkeypatch, capsys, tmp_path):
    import app.security_report as sr
    path = tmp_path / "t.db"
    c = db.connect(str(path))
    security.pause(c, "planning_agents", "isolation alert: test")
    c.close()
    monkeypatch.setattr(sr, "DB_PATH", path)
    sr.main(["x"])
    assert "PAUSED: planning_agents" in capsys.readouterr().out
    sr.main(["x", "--resume", "planning_agents"])
    assert "planning_agents resumed." in capsys.readouterr().out
