"""Step T4: 'plan tomorrow' with the Tree-of-Thought planner, and 'accept'
(Checkpoint 4.1 workflow steps 5-6). Offline: code agents or a fake client."""

import contextlib
import io
from dataclasses import replace
from datetime import date

import pytest

from app import db
from app.cli import handle
from app.coach import CodeCoach
from app.planner import Decision, Plan, check_plan
from app.seed import seed
from app.session import Session
from app.tot import AgentError, Option
from app.tot_fakes import CodePlanner, CodeReviewer
from app.tot_plan import BASIC_LABEL, TotPlan

TODAY = "2026-11-24"
TOMORROW = "2026-11-25"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(c, date.fromisoformat(TODAY))
    return c


def code_agents():
    return CodePlanner(), CodeReviewer(), CodeCoach()


class SplitPlanner(CodePlanner):
    """Always offers a split when it can (to test the split path end to end)."""
    def propose(self, problem, node, task):
        opts = super().propose(problem, node, task)
        splits = [o for o in opts if o.action == "split"]
        return splits or opts


def say(conn, session, text, planning=code_agents):
    return handle(text, session, conn, TODAY, planning=planning)


def sarah(conn):
    s = Session(conn)
    handle("this is Sarah", s, conn, TODAY)
    return s


def uid(conn, name):
    return db.get_user_by_name(conn, name)["user_id"]


def task_by_title(conn, name, title):
    return conn.execute("SELECT * FROM tasks WHERE user_id = ? AND title = ?",
                        (uid(conn, name), title)).fetchone()


# ---------- The preview ----------

def test_plan_tomorrow_uses_the_planning_agents(conn):
    s = sarah(conn)
    out = say(conn, s, "plan tomorrow")
    assert "with the planning agents" in out and "calls" in out
    assert isinstance(s.pending_plan, TotPlan)
    assert "Nothing is saved yet" in out


def test_plan_basic_and_no_agents_use_the_deterministic_planner(conn):
    s = sarah(conn)
    say(conn, s, "plan basic")
    assert type(s.pending_plan) is Plan
    handle("plan tomorrow", s, conn, TODAY)            # planning=None (offline / tests)
    assert type(s.pending_plan) is Plan


def test_a_preview_writes_no_task(conn):
    before = [tuple(r) for r in conn.execute("SELECT * FROM tasks ORDER BY task_id")]
    say(conn, sarah(conn), "plan tomorrow")
    assert [tuple(r) for r in conn.execute("SELECT * FROM tasks ORDER BY task_id")] == before


def test_each_run_is_logged_with_numbers_only(conn):
    say(conn, sarah(conn), "plan tomorrow")
    row = conn.execute("SELECT * FROM tot_runs").fetchone()
    assert row["status"] == "ok" and row["model_calls"] > 0 and row["branches"] > 0
    assert row["user_id"] == uid(conn, "Sarah")


def test_agent_failure_gives_the_labelled_basic_plan(conn):
    class Broken(CodeReviewer):
        def score(self, *a):
            raise AgentError("down")
    s = sarah(conn)
    out = say(conn, s, "plan tomorrow", lambda: (CodePlanner(), Broken(), CodeCoach()))
    assert BASIC_LABEL in out and type(s.pending_plan) is Plan
    assert conn.execute("SELECT status FROM tot_runs").fetchone()["status"] == "fallback"
    assert "Saved your plan" in say(conn, s, "accept")       # the basic plan still saves


def test_a_crash_in_the_state_layer_also_gives_the_basic_plan(conn, monkeypatch):
    import app.tot_mcp as tm
    monkeypatch.setattr(tm, "build_server", lambda *a: (_ for _ in ()).throw(OSError("x")))
    out = say(conn, sarah(conn), "plan tomorrow")
    assert BASIC_LABEL in out


def test_agent_notes_are_never_shown_to_the_user(conn):
    class Noisy(CodePlanner):
        def propose(self, problem, node, task):
            return [replace(o, note="DEVELOPER-ONLY NOTE") for o in
                    super().propose(problem, node, task)]
    out = say(conn, sarah(conn), "plan tomorrow", lambda: (Noisy(), CodeReviewer(), CodeCoach()))
    assert "DEVELOPER-ONLY" not in out


def test_the_why_is_written_by_code_and_names_the_reason(conn):
    s = sarah(conn)
    out = say(conn, s, "plan tomorrow", lambda: (SplitPlanner(), CodeReviewer(), CodeCoach()))
    changed = [d for d in s.pending_plan.decisions if d.why]
    assert changed                                     # something had to give
    for d in changed:
        assert d.why in out
        if d.task["deferred_count"]:
            assert "because of not enough time" in d.why
        else:
            assert d.why == "To make room"


def test_three_mixed_reason_deferrals_ask_instead_of_guessing(conn):
    sid = uid(conn, "Sarah")
    t = db.add_task(conn, sid, "Tax form", "2026-11-20", 60)
    for day, reason in (("2026-11-21", "time"), ("2026-11-22", "conflict"),
                        ("2026-11-23", "priority")):
        db.defer_task(conn, sid, t, day, reason=reason)
    out = say(conn, sarah(conn), "plan tomorrow")
    assert "'Tax form' has moved 3 times for different reasons" in out


def test_more_than_8_tasks_leaves_the_rest_for_later(conn):
    sid = uid(conn, "Sarah")
    for i in range(8):
        db.add_task(conn, sid, f"Extra {i}", TOMORROW, 10)
    s = sarah(conn)
    out = say(conn, s, "plan tomorrow")
    later = [d for d in s.pending_plan.decisions if d.action == "later"]
    assert later and "not planned tonight" in out
    assert say(conn, s, "accept").startswith("Saved your plan")
    for d in later:                                   # untouched
        assert db.get_task(conn, sid, d.task["task_id"])["due_date"] == d.task["due_date"]


# ---------- Accepting ----------

def test_accept_saves_the_plan_and_logs_interventions(conn):
    s = sarah(conn)
    say(conn, s, "plan tomorrow", lambda: (SplitPlanner(), CodeReviewer(), CodeCoach()))
    plan = s.pending_plan
    out = say(conn, s, "accept")
    assert out.startswith("Saved your plan for")
    sid = uid(conn, "Sarah")
    on_day = {t["task_id"]: t for t in db.get_tasks_for_date(conn, sid, TOMORROW)}
    for d in plan.decisions:
        if d.minutes:
            assert on_day[d.task["task_id"]]["estimated_minutes"] in (d.minutes, d.task["estimated_minutes"])
    logged = conn.execute("SELECT task_id, action, intervention_id FROM tot_interventions "
                          "WHERE user_id = ?", (sid,)).fetchall()
    assert len(logged) == len(plan.interventions) > 0
    assert all(r["intervention_id"] for r in logged)
    assert db.get_daily_plan(conn, sid, TOMORROW) is not None


def test_a_split_is_saved_with_its_continuation(conn):
    s = sarah(conn)
    say(conn, s, "plan tomorrow", lambda: (SplitPlanner(), CodeReviewer(), CodeCoach()))
    splits = [d for d in s.pending_plan.decisions if d.action == "split"]
    if not splits:
        pytest.skip("no split chosen by the search on this data")
    d = splits[0]
    say(conn, s, "accept")
    cont = task_by_title(conn, "Sarah", d.task["title"] + " (continued)")
    assert cont["due_date"] == d.new_date and cont["estimated_minutes"] == d.later_minutes


def test_accept_refuses_when_things_changed_since_the_preview(conn):
    s = sarah(conn)
    say(conn, s, "plan tomorrow")
    sid = uid(conn, "Sarah")
    db.add_task(conn, sid, "Something new", TOMORROW, 30)    # e.g. added elsewhere
    out = say(conn, s, "accept")
    assert "Things changed since the preview" in out
    assert conn.execute("SELECT COUNT(*) FROM tot_interventions").fetchone()[0] == 0
    assert db.get_daily_plan(conn, sid, TOMORROW) is None


def test_any_other_command_throws_the_preview_away(conn):
    s = sarah(conn)
    say(conn, s, "plan tomorrow")
    say(conn, s, "briefing")
    assert "no plan waiting" in say(conn, s, "accept")


@pytest.mark.isolation
def test_another_person_cannot_accept_sarahs_plan(conn):
    s = sarah(conn)
    say(conn, s, "plan tomorrow")
    handle("this is Alex", s, conn, TODAY)
    assert "no plan waiting" in say(conn, s, "accept")
    assert conn.execute("SELECT COUNT(*) FROM daily_plans").fetchone()[0] == 0


@pytest.mark.isolation
def test_a_tampered_plan_with_someone_elses_task_saves_nothing(conn):
    s = sarah(conn)
    say(conn, s, "plan tomorrow")
    plan = s.pending_plan
    alex_task = conn.execute("SELECT * FROM tasks WHERE user_id = ?",
                             (uid(conn, "Alex"),)).fetchone()
    d = plan.decisions[0]
    plan.decisions[0] = Decision(alex_task, "keep", 30, d.estimate, 30)
    assert say(conn, s, "accept") == "Task not found."      # same as a missing task
    assert conn.execute("SELECT COUNT(*) FROM daily_plans").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM tot_interventions").fetchone()[0] == 0
    assert conn.execute("SELECT kind FROM security_log ORDER BY log_id DESC"
                        ).fetchone()["kind"] == "cross_user"


def test_outcomes_feed_back_into_success_rates(conn):
    s = sarah(conn)
    say(conn, s, "plan tomorrow")
    say(conn, s, "accept")
    sid = uid(conn, "Sarah")
    for t in db.get_tasks_for_date(conn, sid, TOMORROW):
        db.complete_task(conn, sid, t["task_id"], 30)
    rates = db.get_success_rates(conn, sid, TODAY)
    assert rates and all(done == shown for done, shown in rates.values())


# ---------- New plan actions: shrink and lower ----------

def make(conn, action, minutes=0, new_date=None, need=60):
    sid = uid(conn, "Sarah")
    tid = db.add_task(conn, sid, f"T {action}", TOMORROW, need)
    row = db.get_task(conn, sid, tid)
    from app.estimates import estimate_for
    plan = Plan(TOMORROW, 240, 216, None,
                [Decision(row, action, minutes, estimate_for(conn, sid, row), need,
                          new_date=new_date)])
    return sid, tid, plan


def test_shrink_saves_a_first_step_and_logs_it(conn):
    from app.planner import save_plan
    sid, tid, plan = make(conn, "shrink", 20)
    assert check_plan(plan) == []
    assert save_plan(conn, sid, plan).startswith("Saved")
    assert db.get_task(conn, sid, tid)["estimated_minutes"] == 20
    ev = db.get_task_history(conn, sid, tid)[-1]
    assert ev["event_type"] == "updated" and "first step: 20 min (was 60)" in ev["details"]


def test_lower_moves_and_lowers_priority_with_reason_capacity(conn):
    from app.planner import save_plan
    sid, tid, plan = make(conn, "lower", new_date="2026-11-28")
    assert check_plan(plan) == []
    save_plan(conn, sid, plan)
    t = db.get_task(conn, sid, tid)
    assert (t["due_date"], t["priority"]) == ("2026-11-28", "low")
    kinds = [(e["event_type"], e["reason"]) for e in db.get_task_history(conn, sid, tid)]
    assert ("deferred", "capacity") in kinds and ("updated", None) in kinds


@pytest.mark.parametrize("action, minutes, new_date, problem", [
    ("shrink", 10, None, "15+ min"),
    ("shrink", 60, None, "shorter than the task"),
    ("lower", 0, None, "needs a later day"),
    ("move", 0, TOMORROW, "needs a later day"),
])
def test_bad_new_actions_fail_the_hard_checks(conn, action, minutes, new_date, problem):
    _, _, plan = make(conn, action, minutes, new_date)
    assert any(problem in p for p in check_plan(plan))


def test_lower_past_a_deadline_fails_the_hard_check(conn):
    sid = uid(conn, "Sarah")
    tid = db.add_task(conn, sid, "Due Thu", TOMORROW, 30, deadline="2026-11-26")
    row = db.get_task(conn, sid, tid)
    from app.estimates import estimate_for
    plan = Plan(TOMORROW, 240, 216, None, [Decision(row, "lower", 0, estimate_for(conn, sid, row),
                                                    30, new_date="2026-11-28")])
    assert any("past its deadline" in p for p in check_plan(plan))


def test_the_live_cli_offers_plan_basic_in_help(conn):
    s = sarah(conn)
    assert "plan basic" in say(conn, s, "help")


def test_accept_reruns_the_hard_checks_on_what_was_previewed(conn):
    """Inputs unchanged, but the previewed plan itself is invalid (e.g. tampered
    with in memory): the hard checks catch it and nothing is written."""
    s = sarah(conn)
    say(conn, s, "plan tomorrow")
    plan = s.pending_plan
    d = next(x for x in plan.decisions if x.minutes)
    plan.decisions[plan.decisions.index(d)] = replace(d, action="shrink", minutes=5)
    out = say(conn, s, "accept")
    assert out.startswith("I found a problem with this plan, so nothing was saved")
    assert conn.execute("SELECT COUNT(*) FROM daily_plans").fetchone()[0] == 0


def test_apply_plan_rejects_unknown_actions_and_rolls_back(conn):
    sid = uid(conn, "Sarah")
    tasks = db.get_tasks_for_date(conn, sid, TODAY)
    ops = [{"action": "bring", "task_id": tasks[0]["task_id"], "minutes": 30,
            "later_minutes": 0, "new_date": None},
           {"action": "later", "task_id": tasks[1]["task_id"], "minutes": 0,
            "later_minutes": 0, "new_date": None}]
    with pytest.raises(ValueError, match="Unknown plan action"):
        db.apply_plan(conn, sid, TOMORROW, ops, {})
    assert db.get_task(conn, sid, tasks[0]["task_id"])["due_date"] == TODAY


def test_measured_success_rates_flip_the_decision(conn):
    """4.1 mitigation for a weak critic: scores are weighted by how often each
    intervention actually worked for this user. With a neutral Reviewer, the
    rubric alone defers Sarah's cover letter (fewer changes); once her history
    shows that re-deferring time-pressed tasks rarely got them done but
    splitting usually did, the plan splits it instead."""
    def letter_action(c, s):
        say(c, s, "plan tomorrow", lambda: (CodePlanner(), CodeReviewer(fixed=7), CodeCoach()))
        return next(d.action for d in s.pending_plan.decisions
                    if d.task["title"] == "Write cover letter")

    s = sarah(conn)
    assert letter_action(conn, s) == "move"                  # cold start: neutral rates
    sid = uid(conn, "Sarah")
    for i in range(5):                                       # synthetic past outcomes
        for action, done in (("defer", i == 0), ("split", i != 0)):
            t = db.add_task(conn, sid, f"Old {action} {i}", "2026-11-01", 30)
            db.log_intervention(conn, sid, t, "2026-11-01", action, "time",
                                f"time-{action}")
            if done:
                db.complete_task(conn, sid, t, 30)
                conn.execute("UPDATE tasks SET completed_at = '2026-11-03 10:00:00' "
                             "WHERE task_id = ?", (t,))
            else:
                db.cancel_task(conn, sid, t)
    conn.commit()
    assert db.get_success_rates(conn, sid, TODAY) == {("defer", "time"): (1, 5),
                                                     ("split", "time"): (4, 5)}
    assert letter_action(conn, sarah(conn)) == "split"
