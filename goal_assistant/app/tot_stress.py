"""Step T5: the 8-task stress test (TA feedback on 4.1 and 5.1, targets in 6.1).

6.1 targets: "8-task planning <=60 s and <=40 calls; beam 3 within 5% of
beam 5"; "every fallback yields a valid plan; fallback rate <10%";
"100% of plans pass hard checks". 4.1: "100% of plans within capacity,
0 missed deadlines caused by the plan".

Each scenario is a SYNTHETIC user in a throwaway in-memory database: 8 tasks
for tomorrow, every one deferred before (so none is "obvious" and the search
must call the agents for every task: the worst case), mixed reasons, some
deadlines, a weekly target, and more work than fits in the day. The full
pipeline runs: MCP state server -> Coach -> Planner <-> Reviewer -> plan.

    python -m app.tot_stress code 200        # free: code agents, beam 3 vs 5 vs exhaustive
    python -m app.tot_stress live 6 3        # Claude: 6 runs at beam 3, 3 at beam 5 (~$2)

Results go to docs/eval/ (JSON + a short Markdown summary).
"""

import json
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from statistics import mean, median

from app import db
from app.coach import CodeCoach
from app.planner import check_plan
from app.session import Session
from app.tot import BEAM_WIDTH, Budget, search
from app.tot_fakes import CodePlanner, CodeReviewer
from app.tot_mcp import plan_run
from app.tot_plan import to_plan

TODAY = "2026-11-24"
PLAN_DATE = "2026-11-25"
OUT = Path(__file__).resolve().parent.parent / "docs" / "eval"
REASONS = ("time", "priority", "conflict", "blocked", "unclear", "other")
TITLES = ("Write report", "Pay bills", "Gym session", "Call plumber", "Read chapter",
          "Plan trip", "Clean garage", "Study Spanish", "Update budget", "Email landlord",
          "Fix bike", "Draft proposal", "Sort photos", "Prepare slides", "Book dentist",
          "Review notes")
MINUTES = (20, 30, 45, 60, 75, 90, 120)
GAP_TARGET = 0.05            # 6.1: beam 3 within 5% of beam 5
MAX_CALLS_TARGET, MAX_SECONDS_TARGET = 40, 60.0


def add_days(iso: str, n: int) -> str:
    return (date.fromisoformat(iso) + timedelta(days=n)).isoformat()


def make_scenario(conn, i: int, rng: random.Random) -> str:
    """One synthetic user with 8 previously-deferred tasks for PLAN_DATE."""
    name = f"Stress{i}"
    uid = db.add_user(conn, name)
    db.set_daily_capacity(conn, uid, rng.choice((180, 240, 300)))
    goal = db.add_goal(conn, uid, "Synthetic goal")
    db.set_weekly_target(conn, uid, goal, "times", 4)
    for title in rng.sample(TITLES, 8):
        minutes = rng.choice(MINUTES)
        deadline = None
        r = rng.random()
        if r < 0.15:
            deadline = PLAN_DATE                          # must be done tomorrow
        elif r < 0.40:
            deadline = add_days(PLAN_DATE, rng.randint(1, 5))
        start = add_days(TODAY, -rng.randint(2, 6))
        tid = db.add_task(conn, uid, title, start, minutes, goal_id=goal if rng.random() < 0.5
                          else None, priority=rng.choice(("high", "normal", "normal", "low")))
        # 1-4 earlier deferrals, ending on PLAN_DATE (so it's due tomorrow)
        n = rng.randint(1, 4)
        days = sorted({add_days(start, k) for k in range(1, 10)}
                      & {add_days(TODAY, -k) for k in range(0, 6)})
        days = [d for d in days if d > start][: n - 1] + [PLAN_DATE]
        for day in days:
            db.defer_task(conn, uid, tid, day, reason=rng.choice(REASONS))
        if deadline:
            conn.execute("UPDATE tasks SET deadline = ? WHERE task_id = ?", (deadline, tid))
    conn.commit()
    return name


def build(n: int, seed: int = 7):
    conn = db.connect(":memory:")
    rng = random.Random(seed)
    names = [make_scenario(conn, i, rng) for i in range(n)]
    return conn, names


def plan_facts(conn, uid, run) -> dict:
    """The 4.1 / 6.1 checks on the plan the USER would see."""
    plan = to_plan(conn, uid, TODAY, run)
    problems = check_plan(plan)
    forced = sum(d.minutes for d in plan.decisions
                 if d.task["deadline"] and d.task["deadline"] <= PLAN_DATE)
    over = plan.planned_minutes - forced > plan.budget
    missed = sum(1 for d in plan.decisions
                 if d.task["deadline"] and d.new_date and d.new_date > d.task["deadline"])
    return {"hard_checks_ok": not problems, "within_capacity": not over,
            "deadlines_missed": missed, "planned": plan.planned_minutes, "budget": plan.budget}


def one_run(conn, name: str, agents: tuple, beam: int, budget: Budget | None = None) -> dict:
    s = Session(conn)
    s.switch_user(name)
    uid = s.current_user_id()
    t0 = time.monotonic()
    run = plan_run(conn, s, TODAY, *agents, beam_width=beam, budget=budget)
    res = run.result
    out = {"user": name, "beam": beam, "status": res.status, "reason": res.reason,
           "score": res.best.score if res.best else None,
           "seconds": round(time.monotonic() - t0, 2), **res.stats,
           "hard_tasks": len(run.problem.tasks)}
    if res.best:
        out.update(plan_facts(conn, uid, run))
    else:
        out.update({"hard_checks_ok": True, "within_capacity": True, "deadlines_missed": 0})
    return out


def gap(a: float | None, b: float | None) -> float | None:
    """How much worse a is than b, as a share of b (0.03 = 3% worse)."""
    if a is None or b is None or b == 0:
        return None
    return round(max(0.0, (b - a) / b), 4)


def summary(rows: list[dict], key="beam3") -> dict:
    ok = [r for r in rows if r["status"] != "fallback"]
    return {
        "runs": len(rows),
        "fallback_rate": round(sum(r["status"] == "fallback" for r in rows) / len(rows), 3),
        "budget_stops": sum(r["status"] == "budget" for r in rows),
        "max_calls": max(r["model_calls"] for r in rows),
        "mean_calls": round(mean(r["model_calls"] for r in rows), 1),
        "max_seconds": max(r["seconds"] for r in rows),
        "median_seconds": median(r["seconds"] for r in rows),
        "hard_checks_ok": f"{sum(r['hard_checks_ok'] for r in rows)}/{len(rows)}",
        "within_capacity": f"{sum(r['within_capacity'] for r in rows)}/{len(rows)}",
        "deadlines_missed": sum(r["deadlines_missed"] for r in rows),
        "mean_score": round(mean(r["score"] for r in ok), 3) if ok else None,
    }


# ---------- Code agents: free, many scenarios, exhaustive search possible ----------

def code_study(n: int) -> dict:
    conn, names = build(n)
    agents = lambda: (CodePlanner(), CodeReviewer(), CodeCoach())   # noqa: E731
    rows3, rows5, gaps5, gapsx = [], [], [], []
    for name in names:
        r3 = one_run(conn, name, agents(), 3)
        r5 = one_run(conn, name, agents(), 5,
                     Budget(max_calls=10**6, max_seconds=10**6))
        # Exhaustive: every combination of the Planner's options (unlimited beam).
        s = Session(conn)
        s.switch_user(name)
        from app.tot_state import build_problem
        prob = build_problem(conn, s.current_user_id(), TODAY)
        ex = search(prob, CodePlanner(), CodeReviewer(), beam_width=10**6,
                    budget=Budget(max_calls=10**6, max_seconds=10**6))
        rows3.append(r3)
        rows5.append(r5)
        gaps5.append(gap(r3["score"], r5["score"]))
        gapsx.append(gap(r3["score"], ex.best.score if ex.best else None))
    g5 = [g for g in gaps5 if g is not None]
    gx = [g for g in gapsx if g is not None]
    return {"agents": "code (CodePlanner / CodeReviewer)", "scenarios": n,
            "beam3": summary(rows3), "beam5_unlimited": summary(rows5),
            "gap_beam3_vs_beam5": {"mean": round(mean(g5), 4), "max": max(g5),
                                   "within_5pct": f"{sum(g <= GAP_TARGET for g in g5)}/{len(g5)}"},
            "gap_beam3_vs_exhaustive": {"mean": round(mean(gx), 4), "max": max(gx),
                                        "within_5pct": f"{sum(g <= GAP_TARGET for g in gx)}/{len(gx)}"},
            "rows": rows3}


# ---------- Claude agents: the real thing (costs money) ----------

def live_study(n3: int, n5: int) -> dict:
    from app.tot_agents import ClaudeCoach, ClaudePlanner, ClaudeReviewer, total_cost
    conn, names = build(max(n3, n5))
    rows3, rows5, cost = [], [], 0.0
    for name in names[:n3]:
        a = (ClaudePlanner(), ClaudeReviewer(), ClaudeCoach())
        r = one_run(conn, name, a, BEAM_WIDTH)
        r["cost_usd"] = total_cost(*a)
        cost += r["cost_usd"]
        rows3.append(r)
        print(f"  beam 3 {name}: {r['status']} {r['model_calls']} calls {r['seconds']} s "
              f"score {r['score']} ${r['cost_usd']}", flush=True)
    for name in names[:n5]:
        a = (ClaudePlanner(), ClaudeReviewer(), ClaudeCoach())
        # Quality comparison only: beam 5 needs more than 40 calls, so its budget is lifted.
        r = one_run(conn, name, a, 5, Budget(max_calls=100, max_seconds=300))
        r["cost_usd"] = total_cost(*a)
        cost += r["cost_usd"]
        rows5.append(r)
        print(f"  beam 5 {name}: {r['status']} {r['model_calls']} calls {r['seconds']} s "
              f"score {r['score']} ${r['cost_usd']}", flush=True)
    gaps = [gap(a["score"], b["score"]) for a, b in zip(rows3, rows5)]
    gaps = [g for g in gaps if g is not None]
    return {"agents": "Claude (Planner sonnet-5-5, Reviewer + Coach haiku-5-5, effort low)",
            "beam3": summary(rows3), "beam5_lifted_budget": summary(rows5) if rows5 else None,
            "gap_beam3_vs_beam5": {"values": gaps, "mean": round(mean(gaps), 4) if gaps else None,
                                   "within_5pct": f"{sum(g <= GAP_TARGET for g in gaps)}/{len(gaps)}"},
            "total_cost_usd": round(cost, 4), "rows": rows3 + rows5}


def save(name: str, result: dict) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"tot_stress_{name}.json"
    path.write_text(json.dumps(result, indent=1))
    return path


def main(argv: list[str]) -> None:
    mode = argv[0] if argv else "code"
    if mode == "code":
        result = code_study(int(argv[1]) if len(argv) > 1 else 200)
    else:
        result = live_study(int(argv[1]) if len(argv) > 1 else 6,
                            int(argv[2]) if len(argv) > 2 else 3)
    path = save(mode, result)
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=1))
    print(f"saved {path}")


if __name__ == "__main__":
    main(sys.argv[1:])
