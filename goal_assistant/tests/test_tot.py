"""Step T1: the Tree-of-Thought search (Checkpoint 4.1), with code-only agents.

Every number promised in 4.1 is checked: branching 3, beam width 3, depth
limit 8, prune below 5.0, ties within 0.3, 40 calls / 60 s, the hard checks,
the rubric weights, and the fallback. Nothing may be written to the database.
"""

import contextlib
import io
from datetime import date

import pytest

from app import db
from app.seed import seed
from app.tot import (BEAM_WIDTH, MAX_CALLS, MAX_DEPTH, PRUNE_BELOW, WEIGHTS, AgentError,
                     Budget, Decision, Node, Option, PlanningProblem, TaskInfo,
                     adjusted_fit, capacity_score, deadline_score, disruption_score,
                     hard_check, is_obvious, ranking, score_node, search)
from app.tot_fakes import CodePlanner, CodeReviewer
from app.tot_state import build_problem

TODAY = "2026-11-24"
PLAN = "2026-11-25"


def task(i, minutes=60, deadline=None, deferred=0, reasons=(), title=None, target=False):
    return TaskInfo(i, title or f"Task {i}", TODAY, minutes, deadline, "normal", deferred,
                    reasons, None, target)


def problem(tasks, capacity=240, budget=216, **kw):
    return PlanningProblem(PLAN, capacity, budget, tuple(tasks), **kw)


def hard_tasks(n, minutes=60):
    """Tasks that always need a real decision (deferred before)."""
    return [task(i, minutes, deferred=1, reasons=("time",)) for i in range(1, n + 1)]


# ---------- Rubric and settings match 4.1 ----------

def test_settings_match_checkpoint_4_1():
    assert (BEAM_WIDTH, MAX_DEPTH, PRUNE_BELOW, MAX_CALLS) == (3, 8, 5.0, 40)
    assert WEIGHTS == {"deadline": 0.30, "capacity": 0.25, "reason_fit": 0.20,
                       "progress": 0.15, "disruption": 0.10}
    assert sum(WEIGHTS.values()) == pytest.approx(1.0)


def test_capacity_score_rewards_a_10_to_15_percent_buffer():
    p = problem([], capacity=200, budget=180)

    def used(m):
        return capacity_score(p, Node((Decision(task(1, m), Option("schedule", m), 7, 7),)))
    assert used(175) == 10.0 and used(180) == 10.0          # 87.5% and 90%
    assert used(190) < 10.0 and used(200) == 0.0            # buffer too small / none
    assert 3.0 <= used(60) < 10.0                           # a very empty day


def test_deadline_score_prefers_doing_deadline_tasks():
    p = problem([])
    t = task(1, 60, deadline="2026-11-27")
    done = Node((Decision(t, Option("schedule", 60), 7, 7),))
    moved = Node((Decision(t, Option("move", new_date="2026-11-26"), 7, 7),))
    assert deadline_score(p, done) == 10.0 > deadline_score(p, moved)


def test_disruption_counts_changes():
    a, b = task(1), task(2)
    calm = Node((Decision(a, Option("schedule", 60), 7, 7), Decision(b, Option("schedule", 60), 7, 7)))
    busy = Node((Decision(a, Option("split", 30, 30, "2026-11-26"), 7, 7),
                 Decision(b, Option("defer", new_date="2026-11-26"), 7, 7)))
    assert disruption_score(calm) == 10.0 and disruption_score(busy) == 0.0


def test_total_is_the_weighted_rubric():
    n = score_node(problem([], capacity=100, budget=90),
                   Node((Decision(task(1, 88), Option("schedule", 88), 6.0, 8.0),)))
    parts = dict(n.parts)
    assert n.score == pytest.approx(sum(WEIGHTS[k] * parts[k] for k in WEIGHTS), abs=0.01)
    assert parts["reason_fit"] == 6.0 and parts["progress"] == 8.0


# ---------- Hard checks (code, before any scoring) ----------

@pytest.mark.parametrize("t,o,problem_text", [
    (task(1, 60), Option("schedule", 45), "whole task"),
    (task(1, 45), Option("split", 25, 20, "2026-11-26"), "60+"),
    (task(1, 90), Option("split", 60, 20, "2026-11-26"), "add up"),
    (task(1, 70), Option("split", 50, 20, "2026-11-26"), "under 30"),
    (task(1, 60), Option("shrink", 60), "less than the original"),
    (task(1, 60), Option("shrink", 10), "15+"),
    (task(1, 60), Option("move", 30, new_date="2026-11-27"), "plans nothing"),
    (task(1, 60), Option("move", new_date=PLAN), "after the plan day"),
    (task(1, 60), Option("move", new_date="2026-12-31"), "two weeks"),
    (task(1, 60, deadline="2026-11-26"), Option("move", new_date="2026-11-28"), "deadline"),
    (task(1, 60), Option("defer", new_date="2026-11-28"), "next day"),
    (task(1, 300), Option("schedule", 300), "budget"),
    (task(1, 60), Option("teleport"), "unknown action"),
])
def test_hard_checks_prune_bad_options(t, o, problem_text):
    why = hard_check(problem([t]), Node(), t, o)
    assert why is not None and problem_text in why


def test_a_task_due_by_the_plan_day_may_go_over_budget():
    t = task(1, 300, deadline=PLAN)
    assert hard_check(problem([t]), Node(), t, Option("schedule", 300)) is None


def test_good_options_pass():
    t = task(1, 90)
    for o in [Option("schedule", 90), Option("split", 60, 30, "2026-11-26"),
              Option("shrink", 45), Option("move", new_date="2026-11-28"),
              Option("lower_priority", new_date="2026-11-27"),
              Option("defer", new_date="2026-11-26")]:
        assert hard_check(problem([t]), Node(), t, o) is None, o.action


# ---------- The search ----------

def test_beam_never_keeps_more_than_its_width():
    r = search(problem(hard_tasks(6, 40)), CodePlanner(), CodeReviewer())
    assert all(len(scores) <= BEAM_WIDTH for _, scores in r.beam_history)


def test_every_task_gets_exactly_one_decision_in_order():
    tasks = hard_tasks(5, 50)
    r = search(problem(tasks), CodePlanner(), CodeReviewer())
    assert [d.task.task_id for d in r.best.decisions] == [t.task_id for t in tasks]


def test_the_best_plan_passes_every_hard_check():
    p = problem(hard_tasks(8, 45))
    r = search(p, CodePlanner(), CodeReviewer())
    node = Node()
    for d in r.best.decisions:
        assert hard_check(p, node, d.task, d.option) is None
        node = Node(node.decisions + (d,))
    assert r.best.planned <= p.budget


def test_planner_is_asked_for_3_options_and_extra_ones_are_ignored():
    class Chatty(CodePlanner):
        def propose(self, problem, node, task):
            return [Option("defer", new_date="2026-11-26")] * 2 + super().propose(problem, node, task) * 3
    r = search(problem(hard_tasks(2)), Chatty(), CodeReviewer())
    assert r.stats["nodes_generated"] <= BEAM_WIDTH * 3 * 2


def test_obvious_tasks_need_no_model_call():
    easy = [task(i, 20) for i in range(1, 4)]
    planner, reviewer = CodePlanner(), CodeReviewer()
    r = search(problem(easy), planner, reviewer)
    assert planner.calls == reviewer.calls == 0 and r.stats["model_calls"] == 0
    assert all(d.option.action == "schedule" for d in r.best.decisions)


def test_call_math_for_8_hard_tasks_fits_the_40_call_budget():
    """5.1: 3 Planner calls + 1 batched Reviewer call per task = 32 for 8 tasks."""
    r = search(problem(hard_tasks(8, 25), budget=600, capacity=700), CodePlanner(), CodeReviewer())
    assert r.status == "ok"
    assert r.stats["reviewer_calls"] <= 8
    assert r.stats["planner_calls"] <= 1 + 3 * 7          # 1 node at depth 1, then <=3
    assert r.stats["model_calls"] <= 32 <= MAX_CALLS


def test_running_out_of_calls_completes_the_best_plan_by_code():
    r = search(problem(hard_tasks(8, 30)), CodePlanner(), CodeReviewer(),
               budget=Budget(max_calls=5))
    assert r.status == "budget" and r.stats["model_calls"] <= 5
    assert len(r.best.decisions) == 8                     # still a complete plan
    assert any(d.review_note == "completed by code" for d in r.best.decisions)


def test_running_out_of_time_stops_the_search():
    clock = iter(range(0, 1000, 20)).__next__            # every look at the clock = +20 s
    r = search(problem(hard_tasks(8, 30)), CodePlanner(), CodeReviewer(),
               budget=Budget(clock=clock))
    assert r.status == "budget" and len(r.best.decisions) == 8


def test_options_below_5_are_pruned_and_no_survivor_means_fallback():
    """Fit 0 and progress 0 from the Reviewer, and only 'defer' on offer:
    deadline 10*0.30 + capacity 3.2*0.25 + disruption 0 = 3.8 < 5.0."""
    class OnlyDefer(CodePlanner):
        def propose(self, problem, node, task):
            return [Option("defer", new_date="2026-11-26")]
    r = search(problem(hard_tasks(3)), OnlyDefer(), CodeReviewer(fixed=0.0))
    assert r.status == "fallback" and r.best is None
    assert r.stats["pruned_score"] == 1 and "passed the checks" in r.reason


def test_a_branch_just_above_5_survives_and_one_below_is_pruned():
    from app.tot import _select
    t = task(1)
    base = {"problem": problem([t]), "task": t, "beam_width": 3, "next_id": 0,
            "pruned_score": 0}
    # schedule 60 of 240 (25% used): deadline 10, capacity 10-(0.85-0.25)*8 = 5.2,
    # disruption 10 -> 3.0 + 1.3 + 1.0 = 5.3 with Reviewer parts at 0
    keep = _select({**base, "scored": [(Node(), Option("schedule", 60), 0.0, 0.0, "")]})
    assert len(keep["beam"]) == 1 and keep["beam"][0].score == pytest.approx(5.3, abs=0.01)
    o = Option("defer", new_date="2026-11-26")
    gone = _select({**base, "scored": [(Node(), o, 0.0, 0.0, "")]})
    assert gone["beam"] == [] and gone["pruned_score"] == 1


def test_an_agent_failure_means_fallback():
    class Broken(CodeReviewer):
        def score(self, problem, task, candidates):
            raise AgentError("invalid JSON twice")
    r = search(problem(hard_tasks(2)), CodePlanner(), Broken())
    assert r.status == "fallback" and "invalid JSON" in r.reason


def test_reviewer_returning_the_wrong_count_is_an_agent_failure():
    class Short(CodeReviewer):
        def score(self, problem, task, candidates):
            return super().score(problem, task, candidates)[:1]
    assert search(problem(hard_tasks(2)), CodePlanner(), Short()).status == "fallback"


def test_capacity_used_up_defers_the_rest_by_code():
    tasks = [task(1, 216, deferred=1, reasons=("time",))] + hard_tasks(3)[1:]
    planner = CodePlanner()
    r = search(problem(tasks), planner, CodeReviewer())
    assert r.reason == "capacity used up"
    assert [d.option.action for d in r.best.decisions[1:]] == ["defer", "defer"]


def test_deadline_task_is_never_moved_past_its_deadline():
    t = task(1, 120, deadline=PLAN, deferred=2, reasons=("time", "time"))
    r = search(problem([t] + hard_tasks(3)[1:]), CodePlanner(), CodeReviewer())
    first = r.best.decisions[0]
    assert first.option.action == "schedule" and first.option.minutes == 120


def test_ties_go_to_more_buffer_then_fewer_changes():
    p = problem([], capacity=200, budget=180)
    a = Node((Decision(task(1), Option("schedule", 60), 7, 7),), score=8.0)
    b = Node((Decision(task(1), Option("split", 30, 30, "2026-11-26"), 7, 7),), score=8.2)
    assert sorted([a, b], key=ranking(p))[0] is b             # more buffer wins the tie
    c = Node((Decision(task(1), Option("schedule", 30), 7, 7),), score=8.0)
    d = Node((Decision(task(1), Option("shrink", 30), 7, 7),), score=8.1)
    assert sorted([d, c], key=ranking(p))[0] is c             # same buffer: fewer changes
    e = Node((Decision(task(1), Option("schedule", 60), 7, 7),), score=9.0)
    assert sorted([b, e], key=ranking(p))[0] is e             # a real gap: score wins


def test_intervention_success_rate_adjusts_fit_only_with_enough_data():
    t = task(1, reasons=("time",))
    o = Option("split", 30, 30, "2026-11-26")
    assert adjusted_fit(problem([], success_rates={("split", "time"): (1, 2)}), t, o, 8.0) == 8.0
    good = problem([], success_rates={("split", "time"): (4, 4)})
    bad = problem([], success_rates={("split", "time"): (0, 4)})
    assert adjusted_fit(good, t, o, 8.0) == 9.0 and adjusted_fit(bad, t, o, 8.0) == 4.0


def test_beam_width_can_be_changed_for_the_stress_test():
    p = problem(hard_tasks(5, 40))
    r5 = search(p, CodePlanner(), CodeReviewer(), beam_width=5)
    assert all(len(s) <= 5 for _, s in r5.beam_history) and r5.stats["beam_width"] == 5


def test_search_is_a_langchain_pipeline():
    import app.tot as tot
    assert "RunnableLambda" in open(tot.__file__).read()


# ---------- The problem is built from ONE user's data, read only ----------

@pytest.fixture
def seeded():
    conn = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(conn, date.fromisoformat(TODAY))
    yield conn
    conn.close()


def uid(conn, name):
    return db.get_user_by_name(conn, name)["user_id"]


@pytest.mark.isolation
def test_problem_holds_only_the_session_users_tasks(seeded):
    sarah = uid(seeded, "Sarah")
    p = build_problem(seeded, sarah, TODAY)
    owners = {seeded.execute("SELECT user_id FROM tasks WHERE task_id = ?",
                             (t.task_id,)).fetchone()[0] for t in p.tasks}
    assert owners == {sarah}


def test_problem_uses_4_1_order_and_realistic_minutes(seeded):
    p = build_problem(seeded, uid(seeded, "Sarah"), TODAY)
    assert p.tasks[0].title == "Interview prep"                 # deadline first
    letter = next(t for t in p.tasks if t.title == "Write cover letter")
    assert letter.minutes == 75 and letter.reasons == ("time",)   # her usual, not 45


def test_more_than_8_tasks_are_not_planned_tonight(seeded):
    alex = uid(seeded, "Alex")
    for i in range(7):
        db.add_task(seeded, alex, f"Extra {i}", PLAN, 10)
    p = build_problem(seeded, alex, TODAY)
    assert len(p.tasks) == MAX_DEPTH and len(p.not_planned) == 2


def test_search_never_writes_to_the_database(seeded):
    before = seeded.execute("SELECT COUNT(*) FROM task_events").fetchone()[0]
    for name in ("Alex", "Sarah", "Michael"):
        search(build_problem(seeded, uid(seeded, name), TODAY), CodePlanner(), CodeReviewer())
    assert seeded.execute("SELECT COUNT(*) FROM task_events").fetchone()[0] == before


def test_low_rating_gives_a_lighter_budget(seeded):
    sarah = uid(seeded, "Sarah")
    normal = build_problem(seeded, sarah, TODAY).budget
    db.save_daily_review(seeded, sarah, TODAY, 1, None)
    assert build_problem(seeded, sarah, TODAY).budget < normal


def test_when_deadline_tasks_overfill_the_day_the_rest_is_deferred():
    """Found by the T5 stress test: deadline tasks alone (240 min) are over the
    162-min budget; every other task must then be deferred, not kept."""
    forced = tuple(task(i, minutes=80, deadline="2026-11-25") for i in (1, 2, 3))
    rest = tuple(task(i, minutes=60, deferred=1, reasons=("time",)) for i in (4, 5, 6))
    r = search(problem(forced + rest, capacity=180, budget=162), CodePlanner(), CodeReviewer())
    acts = {d.task.task_id: d.option.action for d in r.best.decisions}
    assert all(acts[i] == "schedule" for i in (1, 2, 3))
    assert all(acts[i] != "schedule" and next(d for d in r.best.decisions
                                               if d.task.task_id == i).option.minutes == 0
               for i in (4, 5, 6))
