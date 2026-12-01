"""Step T2: the MCP state server and the Coach brief (Checkpoints 4.1, 5.1, 6.1)."""

import asyncio
import contextlib
import io
from datetime import date

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from app import coach, db
from app.mcp_state import StateClient, StateError, build_server
from app.seed import seed
from app.session import NoActiveUser, Session
from app.tot import TaskInfo
from app.tot_fakes import CodePlanner, CodeReviewer
from app.tot_mcp import plan_run

TODAY = "2026-11-24"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(c, date.fromisoformat(TODAY))
    return c


def session_for(conn, name, clock=None):
    s = Session(conn, clock=clock) if clock else Session(conn)
    s.switch_user(name)
    return s


def uid(conn, name):
    return db.get_user_by_name(conn, name)["user_id"]


def task_ids(conn, name):
    return {r["task_id"] for r in conn.execute("SELECT task_id FROM tasks WHERE user_id = ?",
                                               (uid(conn, name),))}


async def with_client(conn, session, fn):
    server = build_server(conn, session, TODAY)
    async with create_connected_server_and_client_session(server._mcp_server) as c:
        return await fn(StateClient(c), c)


def run(conn, session, fn):
    return asyncio.run(with_client(conn, session, fn))


def security_rows(conn):
    return conn.execute("SELECT kind, command, detail FROM security_log").fetchall()


# ---------- The tools match 4.1, and none of them takes a user ----------

def test_the_4_1_tools_are_there(conn):
    async def f(state, c):
        return {t.name: t for t in (await c.list_tools()).tools}
    tools = run(conn, session_for(conn, "Sarah"), f)
    for name in ("get_tasks", "get_capacity", "get_task_history", "search_context",
                 "save_branch_state"):
        assert name in tools


@pytest.mark.isolation
def test_no_tool_has_a_user_parameter(conn):
    async def f(state, c):
        return (await c.list_tools()).tools
    for tool in run(conn, session_for(conn, "Sarah"), f):
        params = set(tool.inputSchema.get("properties", {}))
        assert not params & {"user_id", "user", "name", "user_name", "session_id"}, tool.name


@pytest.mark.isolation
def test_an_injected_user_id_is_rejected_and_logged(conn):
    alex = uid(conn, "Alex")

    async def f(state, c):
        with pytest.raises(StateError, match="does not take: user_id"):
            await state.call("get_tasks", user_id=alex)
    run(conn, session_for(conn, "Sarah"), f)
    rows = security_rows(conn)
    assert any(r["command"] == "mcp:get_tasks" and "user_id" in r["detail"] for r in rows)


@pytest.mark.isolation
def test_get_tasks_only_returns_the_session_users_tasks(conn):
    async def f(state, c):
        return await state.call("get_tasks")
    out = run(conn, session_for(conn, "Sarah"), f)
    got = {t["task_id"] for k in ("tasks", "not_planned", "leave") for t in out[k]}
    assert got and got <= task_ids(conn, "Sarah")


@pytest.mark.isolation
def test_another_users_task_looks_exactly_like_a_missing_one(conn):
    alex_task = min(task_ids(conn, "Alex"))

    async def f(state, c):
        msgs = []
        for tid in (alex_task, 99999):
            with pytest.raises(StateError) as e:
                await state.call("get_task_history", task_id=tid)
            msgs.append(str(e.value))
        return msgs
    a, b = run(conn, session_for(conn, "Sarah"), f)
    assert a == b == "Task not found."
    kinds = [(r["kind"], r["command"]) for r in security_rows(conn)]
    assert kinds == [("cross_user", f"mcp:get_task_history {alex_task}"),
                     ("not_found", "mcp:get_task_history 99999")]


@pytest.mark.isolation
def test_branches_naming_another_users_task_are_not_saved(conn):
    alex_task = min(task_ids(conn, "Alex"))
    sarah_task = min(task_ids(conn, "Sarah"))
    branch = {"branch_id": 1, "parent_id": None, "depth": 1, "action": "schedule",
              "minutes": 30, "score": 8.0, "kept": True}

    async def f(state, c):
        with pytest.raises(StateError, match="Task not found"):
            await state.call("save_branch_state", run_id="r1",
                             branches=[{**branch, "task_id": sarah_task},
                                       {**branch, "branch_id": 2, "task_id": alex_task}])
    run(conn, session_for(conn, "Sarah"), f)
    assert conn.execute("SELECT COUNT(*) FROM tot_branches").fetchone()[0] == 0


def test_branch_records_are_strict(conn):
    sarah_task = min(task_ids(conn, "Sarah"))
    good = {"branch_id": 1, "depth": 1, "task_id": sarah_task, "action": "schedule",
            "minutes": 30, "score": 8.0, "kept": True}

    async def f(state, c):
        with pytest.raises(StateError):                       # extra field
            await state.call("save_branch_state", run_id="r1",
                             branches=[{**good, "user_id": 1}])
        with pytest.raises(StateError, match="unknown action"):
            await state.call("save_branch_state", run_id="r1",
                             branches=[{**good, "action": "delete"}])
        with pytest.raises(StateError):                       # score out of range
            await state.call("save_branch_state", run_id="r1",
                             branches=[{**good, "score": 11}])
    run(conn, session_for(conn, "Sarah"), f)
    assert conn.execute("SELECT COUNT(*) FROM tot_branches").fetchone()[0] == 0


@pytest.mark.isolation
def test_a_user_switch_during_planning_stops_the_tools(conn):
    s = session_for(conn, "Sarah")

    async def f(state, c):
        await state.call("get_capacity")
        s.switch_user("Alex")
        with pytest.raises(StateError, match="session changed"):
            await state.call("get_tasks")
    run(conn, s, f)


@pytest.mark.isolation
def test_a_timeout_during_planning_stops_the_tools(conn):
    now = [0.0]
    s = session_for(conn, "Sarah", clock=lambda: now[0])

    async def f(state, c):
        await state.call("get_capacity")
        now[0] += 11 * 60
        with pytest.raises(StateError, match="session ended"):
            await state.call("get_tasks")
    run(conn, s, f)


def test_no_server_without_someone_identified(conn):
    with pytest.raises(NoActiveUser):
        build_server(conn, Session(conn), TODAY)


def test_search_context_gives_at_most_3_cards_with_ids(conn):
    async def f(state, c):
        a = await state.call("search_context", query="cover letter", reason="mixed", k=10)
        b = await state.call("search_context", query="x", reason="no-such-reason")
        return a, b
    a, b = run(conn, session_for(conn, "Sarah"), f)
    assert len(a["cards"]) == 3 and all(c["intervention_id"] for c in a["cards"])
    assert b["cards"] == []


# ---------- The full run (5.1 evening graph) ----------

def test_coach_and_capacity_run_in_parallel(conn, monkeypatch):
    started = []
    original = StateClient.call

    async def spy(self, tool, **kw):
        started.append(tool)
        return await original(self, tool, **kw)
    monkeypatch.setattr(StateClient, "call", spy)
    plan_run(conn, session_for(conn, "Sarah"), TODAY, CodePlanner(), CodeReviewer())
    # get_capacity is sent before the Coach has finished its lookups
    assert started.index("get_capacity") < started.index("get_task_history")


@pytest.mark.isolation
def test_a_run_only_ever_touches_one_users_tasks(conn):
    s = session_for(conn, "Sarah")
    r = plan_run(conn, s, TODAY, CodePlanner(), CodeReviewer())
    mine = task_ids(conn, "Sarah")
    assert set(r.briefs) <= mine
    assert {b["task_id"] for b in r.result.tree} <= mine
    assert {t.task_id for t in r.problem.tasks} <= mine


def test_every_branch_is_saved_with_its_parent(conn):
    s = session_for(conn, "Sarah")
    r = plan_run(conn, s, TODAY, CodePlanner(), CodeReviewer())
    rows = db.get_branches(conn, uid(conn, "Sarah"), r.run_id)
    assert len(rows) == len(r.result.tree) == r.branches_saved > 0
    ids = {row["branch_id"]: row for row in rows}
    for row in rows:
        assert row["session_id"] == s.session_id
        if row["parent_id"] is None:
            assert row["depth"] == 1
        else:
            assert row["parent_id"] in ids and ids[row["parent_id"]]["depth"] == row["depth"] - 1
            assert ids[row["parent_id"]]["kept"] == 1     # only beam nodes have children
    for depth in {row["depth"] for row in rows}:
        assert sum(row["kept"] for row in rows if row["depth"] == depth) <= 3


def test_a_run_changes_no_task(conn):
    before = conn.execute("SELECT * FROM tasks ORDER BY task_id").fetchall()
    events = conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0]
    plan_run(conn, session_for(conn, "Sarah"), TODAY, CodePlanner(), CodeReviewer())
    assert [tuple(r) for r in conn.execute("SELECT * FROM tasks ORDER BY task_id")] == \
        [tuple(r) for r in before]
    assert conn.execute("SELECT COUNT(*) FROM task_events").fetchone()[0] == events


def test_mcp_run_gives_the_same_plan_as_the_direct_search(conn):
    from app.tot import search
    from app.tot_state import build_problem
    direct = search(build_problem(conn, uid(conn, "Sarah"), TODAY), CodePlanner(),
                    CodeReviewer())
    via = plan_run(conn, session_for(conn, "Sarah"), TODAY, CodePlanner(), CodeReviewer())
    assert [(d.task.task_id, d.option.action, d.option.minutes)
            for d in direct.best.decisions] == \
        [(d.task.task_id, d.option.action, d.option.minutes)
         for d in via.result.best.decisions]


# ---------- The Coach brief (5.1) ----------

def test_sarahs_cover_letter_brief_has_the_facts(conn):
    s = session_for(conn, "Sarah")
    r = plan_run(conn, s, TODAY, CodePlanner(), CodeReviewer())
    brief = next(b for b in r.briefs.values() if b["title"] == "Write cover letter")
    assert brief["session_id"] == s.session_id
    assert brief["deferrals"] == {"count": 1, "by_reason": {"time": 1}, "pattern": "time"}
    assert brief["estimate"]["user_said"] == 45 and brief["estimate"]["usual"] == 75
    assert brief["estimate"]["minutes"] == 75       # corrected by past actuals (4.1)
    ids = [i["intervention_id"] for i in brief["interventions"]]
    assert ids[0] == "time-split" and len(ids) == 3
    assert all(i["success_rate"] is None for i in brief["interventions"])   # no data yet


def test_obvious_tasks_get_no_brief(conn):
    r = plan_run(conn, session_for(conn, "Alex"), TODAY, CodePlanner(), CodeReviewer())
    assert r.briefs == {}


def test_planner_options_cite_the_coach_card(conn):
    r = plan_run(conn, session_for(conn, "Sarah"), TODAY, CodePlanner(), CodeReviewer())
    letter = next(t for t in r.problem.tasks if t.title == "Write cover letter")
    opts = CodePlanner().propose(r.problem, r.result.best.__class__(), letter)
    assert {o.intervention_id for o in opts} <= {"time-split", "time-shrink",
                                                  "time-lighter", "plan-defer",
                                                  "plan-schedule"}
    assert any(o.intervention_id == "time-split" for o in opts)


def task_info(reasons, count=None, deadline=None):
    return TaskInfo(1, "T", "2026-11-25", 60, deadline, "normal",
                    len(reasons) if count is None else count, tuple(reasons))


def history(reasons):
    return {"events": [{"event_type": "deferred", "reason": r} for r in reasons],
            "estimate": {"user_said": 60, "usual": None, "source": "user", "based_on": 0}}


@pytest.mark.parametrize("reasons, pattern, ask", [
    (["time", "time", "conflict"], "time", False),
    (["time", "conflict", "priority"], "mixed", True),       # 6.1: 3+ mixed -> ask
    (["time", "conflict"], "mixed", False),                  # only 2: don't ask yet
    (["capacity", "unspecified"], "none", False),            # says nothing about the user
    ([], "none", False),
])
def test_deferral_pattern_and_when_to_ask(reasons, pattern, ask):
    b = coach.build_brief(task_info(reasons), history(reasons),
                          coach.search_cards(coach.pattern_of(reasons)), {}, "s")
    assert b["deferrals"]["pattern"] == pattern and b["ask_user"] is ask


def test_measured_interventions_come_first_and_new_ones_stay_neutral():
    cards = coach.search_cards("time")
    rates = {("shrink", "time"): (3, 4), ("split", "time"): (1, 2)}   # split: too few
    b = coach.build_brief(task_info(["time"]), history(["time"]), cards, rates, "s")
    first, *rest = b["interventions"]
    assert first["intervention_id"] == "time-shrink" and first["success_rate"] == 0.75
    split = next(i for i in rest if i["action"] == "split")
    assert split["success_rate"] is None and split["shown"] == 2


# ---------- Measured success rates (4.1 / 3.1 feedback) ----------

def test_success_rates_count_completion_within_7_days(conn):
    sarah = uid(conn, "Sarah")
    t1 = db.add_task(conn, sarah, "A", "2026-11-10", 30)
    t2 = db.add_task(conn, sarah, "B", "2026-11-10", 30)
    t3 = db.add_task(conn, sarah, "C", "2026-11-20", 30)
    for t in (t1, t2, t3):
        db.log_intervention(conn, sarah, t, "2026-11-10" if t != t3 else "2026-11-20",
                            "split", "time", "time-split")
    db.complete_task(conn, sarah, t1, 30)
    conn.execute("UPDATE tasks SET completed_at = '2026-11-12 10:00:00' WHERE task_id = ?",
                 (t1,))
    rates = db.get_success_rates(conn, sarah, TODAY)
    # t1 done in time; t2 never done (window over); t3 still inside its window
    assert rates == {("split", "time"): (1, 2)}
    assert db.get_success_rates(conn, uid(conn, "Alex"), TODAY) == {}


@pytest.mark.isolation
def test_an_intervention_cannot_be_logged_on_someone_elses_task(conn):
    with pytest.raises(LookupError):
        db.log_intervention(conn, uid(conn, "Sarah"), min(task_ids(conn, "Alex")),
                            TODAY, "split", "time", "time-split")


def test_session_id_changes_on_each_switch(conn):
    s = session_for(conn, "Sarah")
    first = s.session_id
    s.switch_user("Sarah")
    assert s.session_id and s.session_id != first
    s.end()
    assert s.session_id is None


@pytest.mark.isolation
def test_the_database_layer_also_refuses_another_users_branch(conn):
    """Defence in depth: even without the server's check, db.save_branches
    refuses a branch naming someone else's task, and saves nothing."""
    branch = {"branch_id": 1, "parent_id": None, "depth": 1, "action": "schedule",
              "minutes": 30, "score": 8.0, "kept": True}
    with pytest.raises(LookupError):
        db.save_branches(conn, uid(conn, "Sarah"), "r1", "s1",
                         [{**branch, "task_id": min(task_ids(conn, "Sarah"))},
                          {**branch, "branch_id": 2, "task_id": min(task_ids(conn, "Alex"))}])
    assert conn.execute("SELECT COUNT(*) FROM tot_branches").fetchone()[0] == 0
