"""The thin chat page (app/web.py): one session per browser, text-only display,
strict security headers, and the same handle() as the terminal."""

import contextlib
import io
from datetime import date, datetime, timezone

import pytest
from starlette.testclient import TestClient

from app import db
from app.coach import CodeCoach
from app.seed import seed
from app.tot_fakes import CodePlanner, CodeReviewer
from app.web import CSP, MAX_CHARS, SCRIPT, WebApp, build

TODAY = date.today()


@pytest.fixture
def web():
    conn = db.connect(":memory:", shared=True)
    with contextlib.redirect_stdout(io.StringIO()):
        seed(conn, TODAY)
    return WebApp(conn, planning=lambda: (CodePlanner(), CodeReviewer(), CodeCoach()))


def browser(web):
    return TestClient(build(web))


def say(client, text):
    r = client.post("/api/message", json={"text": text})
    assert r.status_code == 200
    return r.json()


def test_the_page_and_its_security_headers(web):
    c = browser(web)
    r = c.get("/")
    assert r.status_code == 200 and "Goal Assistant" in r.text
    assert r.headers["content-security-policy"] == CSP
    assert "script-src 'self'" in CSP and "'unsafe-inline'" not in CSP
    assert r.headers["x-content-type-options"] == "nosniff"
    assert c.get("/app.js").headers["content-type"].startswith("text/javascript")


def test_replies_are_shown_as_text_never_html():
    """Replies carry user data (titles), so the page must not interpret them."""
    assert "textContent" in SCRIPT
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert risky not in SCRIPT


def test_it_is_the_same_assistant_as_the_terminal(web):
    c = browser(web)
    assert say(c, "tasks")["reply"] == "Who am I talking to? Say 'This is <name>'."
    out = say(c, "this is sarah")
    assert out["reply"].startswith("Hi Sarah!") and out["user"] == "Sarah"
    assert "Write cover letter" in say(c, "tasks")["reply"]
    plan = say(c, "plan tomorrow")["reply"]
    assert "with the planning agents" in plan
    assert say(c, "accept")["reply"].startswith("Saved your plan")
    assert say(c, "undo")["reply"].startswith("Undid the plan")
    assert say(c, "bye")["user"] is None


@pytest.mark.isolation
def test_two_browsers_never_share_a_session(web):
    sarah, other = browser(web), browser(web)
    say(sarah, "this is sarah")
    out = say(other, "tasks")
    assert out["reply"] == "Who am I talking to? Say 'This is <name>'." and out["user"] is None
    assert "Write cover letter" not in out["reply"]
    assert sarah.cookies["ga_session"] != other.cookies["ga_session"]


@pytest.mark.isolation
def test_a_made_up_cookie_gets_a_fresh_empty_session(web):
    sarah = browser(web)
    say(sarah, "this is sarah")
    r = TestClient(build(web)).post("/api/message", json={"text": "tasks"},
                                    headers={"cookie": "ga_session=guessed-value"})
    assert r.json()["user"] is None and "Write cover letter" not in r.json()["reply"]
    assert "ga_session=guessed-value" not in r.headers["set-cookie"]


def test_the_cookie_is_httponly_and_samesite_strict(web):
    r = browser(web).post("/api/message", json={"text": "help"})
    header = r.headers["set-cookie"].lower()
    assert "httponly" in header and "samesite=strict" in header


def test_bad_input_is_handled_politely(web):
    c = browser(web)
    assert "too long" in say(c, "x" * (MAX_CHARS + 1))["reply"]
    assert say(c, "")["reply"].startswith("Type a message")
    r = c.post("/api/message", content=b"not json", headers={"content-type": "application/json"})
    assert r.status_code == 200 and r.json()["reply"].startswith("Type a message")
    assert say(c, 123)["reply"].startswith("Type a message")
    r = c.post("/api/message", json={"text": ["a", "list"]})
    assert r.json()["reply"].startswith("Type a message")


def test_titles_with_html_come_back_as_plain_json_text(web):
    c = browser(web)
    say(c, "this is sarah")
    say(c, "add task <script>alert(1)</script> tomorrow 10m")
    r = c.post("/api/message", json={"text": "tasks tomorrow"})
    assert r.headers["content-type"].startswith("application/json")
    assert "<script>alert(1)</script>" in r.json()["reply"]      # data, shown via textContent


@pytest.mark.isolation
def test_notices_carry_names_only(web):
    web.post_notices(datetime(TODAY.year, TODAY.month, TODAY.day, 7, 31, tzinfo=timezone.utc))
    notices = browser(web).get("/api/notices?after=0").json()["notices"]
    assert [n["text"] for n in notices] == [
        f"{name}, your morning briefing is ready. Say 'this is {name}' to see it."
        for name in ("Alex", "Sarah", "Michael")]
    assert browser(web).get("/api/notices?after=3").json()["notices"] == []
    assert browser(web).get("/api/notices?after=x").status_code == 200


def test_old_browser_sessions_are_forgotten_beyond_the_limit(web, monkeypatch):
    import app.web as w
    monkeypatch.setattr(w, "MAX_SESSIONS", 3)
    first = browser(web)
    say(first, "this is sarah")
    for _ in range(3):
        say(browser(web), "help")
    assert len(web.sessions) == 3
    assert say(first, "tasks")["user"] is None            # its session was dropped
