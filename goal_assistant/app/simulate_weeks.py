"""Simulated weeks: ToT + retrieval planning vs. a baseline (Checkpoint 4.1).

4.1: "I will compare ToT + retrieval planning against a baseline (SQL data +
generic 'reschedule' advice) on synthetic users Alex, Sarah, and Michael over
simulated weeks, measuring deferred tasks completed within 7 days, repeat
deferrals, suggestion acceptance, and planned vs. actual minutes.
Success criterion: at least 15 percentage points more deferred tasks completed
than the baseline, with planning under 60 seconds."

    python -m app.simulate_weeks            # 3 users x 14 days (+7 to finish), both arms

READ THIS FIRST: a simulation needs a model of how a (synthetic) person behaves,
and the result depends on it. These assumptions are written down here so they
can be questioned; the run shows the PIPELINE works end to end on realistic
data, not that real people would benefit by this much.

Behaviour model (the same random draws for both arms, so the comparison is fair):
  * Every task has a hidden obstacle, the true reason it may slip: none, time,
    unclear, conflict, blocked or priority (mix depends on the user). When a
    task is missed, the user defers it with that true reason.
  * A planned task is done with probability:
      none      0.90
      time      0.35 if the planned block is >= 60 min, else 0.85
      unclear   0.85 if it was shrunk to a first step, else 0.30 (a done first
                step leaves the rest as a new task with the obstacle gone)
      conflict  0.10 until the clash is over (2 days after it was first due), then 0.90
      blocked   0.05 until it is unblocked (3 days after first due), then 0.90
      priority  0.40; 0.60 once its priority has been lowered
  * The day has room for the user's capacity in TRUE minutes; tasks are done in
    plan order and whatever doesn't fit is missed ("time").
  * True durations are 1.4x what the user estimates (planning fallacy).
  * Every plan is accepted, so "suggestion acceptance" is 100% by construction
    in both arms and is reported as not measurable here.
A SECOND behaviour model, "persistent", asks how much the answer depends on
these assumptions: obstacles do NOT clear up by themselves soon (unclear 0.10
without a first step; clashes last 4 days and blockers 5; a >= 60-minute block
is done with 0.25). Both models are always reported.
Arms:
  baseline  the deterministic planner (SQL facts; keep / move to the next day /
            split only when the day is full) = "generic reschedule"
  tot       the Tree-of-Thought planner with the code Planner and Reviewer
            (app/tot_fakes.py) and 3.1 retrieval (estimates from similar tasks)
"""

import contextlib
import hashlib
import io
import json
import random
import time
from datetime import date, timedelta
from pathlib import Path
from statistics import mean

from app import db, estimates
from app.coach import CodeCoach
from app.planner import accept_plan, make_plan
from app.session import Session
from app.tot_fakes import CodePlanner, CodeReviewer
from app.tot_plan import TotPlan, accept_tot_plan, make_tot_plan

START = "2026-11-02"
DAYS, TAIL = 14, 7
OPTIMISM = 1.4                 # true minutes = 1.4 x the user's estimate
OUT = Path(__file__).resolve().parent.parent / "docs" / "eval"
MODELS = {   # obstacle -> numbers used by World.chance (see the docstring)
    "easy": {"time_big": 0.35, "unclear": 0.30, "conflict_days": 2, "blocked_days": 3},
    "persistent": {"time_big": 0.25, "unclear": 0.10, "conflict_days": 4, "blocked_days": 5},
}

USERS = {
    "Alex": {"capacity": 180, "obstacles": {"none": 4, "unclear": 3, "time": 1, "conflict": 1},
             "tasks": [("Morning run", 30), ("Plan weekly meals", 20), ("Stretching", 15),
                       ("Read training article", 20), ("Book physio", 15),
                       ("Write race plan", 45)]},
    "Sarah": {"capacity": 240, "obstacles": {"none": 3, "time": 4, "blocked": 1, "priority": 1},
              "tasks": [("Write cover letter", 45), ("Update CV", 60), ("Call recruiter", 30),
                        ("Interview prep", 90), ("Research companies", 45),
                        ("Write thank-you email", 20)]},
    "Michael": {"capacity": 120, "obstacles": {"none": 4, "conflict": 3, "priority": 1,
                                               "unclear": 1},
                "tasks": [("Spanish lesson", 20), ("Spanish homework", 25),
                          ("Return library books", 15), ("Water the plants", 10),
                          ("Fix the shelf", 40), ("Call the council", 15)]},
}


def day(n: int) -> str:
    return (date.fromisoformat(START) + timedelta(days=n)).isoformat()


def draw(*key) -> float:
    """A random number fixed by its key, so both arms see the same luck."""
    h = hashlib.sha256("|".join(map(str, key)).encode()).hexdigest()
    return int(h[:12], 16) / 16**12


class World:
    """One arm's synthetic household and its hidden facts."""

    def __init__(self, arm: str, retriever: bool, model: str = "easy"):
        self.arm, self.m = arm, MODELS[model]
        self.conn = db.connect(":memory:")
        self.truth: dict[int, dict] = {}            # task_id -> hidden facts
        self.lineage: dict[int, int] = {}           # task_id -> original task_id
        self.first_deferral: dict[int, int] = {}    # original -> day of first miss
        self.done_day: dict[int, int] = {}          # original -> day all parts done
        self.open_parts: dict[int, set] = {}        # original -> open part ids
        self.misses: dict[int, int] = {}            # original -> user deferrals
        self.plan_seconds: list[float] = []
        self.minute_errors: list[float] = []
        self.users = {name: db.add_user(self.conn, name) for name in USERS}
        for name, u in USERS.items():
            db.set_daily_capacity(self.conn, self.users[name], u["capacity"])
        if retriever:
            from app.retrieval import Retriever
            estimates.use_retriever(Retriever(self.conn))
        else:
            estimates.use_retriever(None)

    def add(self, name: str, n_day: int, k: int) -> None:
        uid, u = self.users[name], USERS[name]
        rng = random.Random(f"{name}-{n_day}-{k}")
        title, est = rng.choice(u["tasks"])
        kinds = [o for o, w in u["obstacles"].items() for _ in range(w)]
        obstacle = rng.choice(kinds)
        tid = db.add_task(self.conn, uid, title, day(n_day + 1), est)
        self.truth[tid] = {"true": round(est * OPTIMISM), "obstacle": obstacle,
                           "first_due": n_day + 1, "lowered": False, "shrunk": False}
        self.lineage[tid] = tid
        self.open_parts[tid] = {tid}

    def adopt_new_parts(self, uid: int) -> None:
        """Split continuations created by an accepted plan inherit their parent."""
        for row in self.conn.execute("SELECT * FROM tasks WHERE user_id = ?", (uid,)):
            if row["task_id"] in self.truth or not row["title"].endswith(" (continued)"):
                continue
            parent = self.conn.execute(
                "SELECT task_id FROM task_events WHERE event_type = 'split' AND details "
                "LIKE ? AND user_id = ?", (f"%(task {row['task_id']})%", uid)).fetchone()
            pid = parent["task_id"]
            p, total = self.truth[pid], self.truth[pid]["true"]
            first = self.conn.execute("SELECT estimated_minutes FROM tasks WHERE task_id = ?",
                                      (pid,)).fetchone()[0]
            share = row["estimated_minutes"] / (first + row["estimated_minutes"])
            self.truth[row["task_id"]] = {**p, "true": max(5, round(total * share))}
            p["true"] = max(5, total - self.truth[row["task_id"]]["true"])
            root = self.lineage[pid]
            self.lineage[row["task_id"]] = root
            self.open_parts[root].add(row["task_id"])

    def plan(self, name: str, n_day: int) -> None:
        s = Session(self.conn)
        s.switch_user(name)
        uid = s.current_user_id()
        t0 = time.monotonic()
        if self.arm == "tot":
            plan = make_tot_plan(self.conn, s, day(n_day),
                                 lambda: (CodePlanner(), CodeReviewer(), CodeCoach()))
            self.plan_seconds.append(time.monotonic() - t0)
            if not plan.decisions:
                return
            if isinstance(plan, TotPlan):
                accept_tot_plan(self.conn, uid, day(n_day), plan)
            else:
                accept_plan(self.conn, uid, day(n_day), plan)
        else:
            plan = make_plan(self.conn, uid, day(n_day))
            self.plan_seconds.append(time.monotonic() - t0)
            if plan.decisions:
                accept_plan(self.conn, uid, day(n_day), plan)
        for d in plan.decisions:
            t = self.truth.get(d.task["task_id"])
            if t is None:
                continue
            if d.action == "shrink":
                t["shrunk"] = True
            if d.action == "lower":
                t["lowered"] = True
            if d.minutes:                       # planned vs (true) actual minutes
                share = d.minutes / max(d.planning_minutes, 1)
                actual = t["true"] * (share if d.action in ("split", "shrink") else 1)
                self.minute_errors.append(abs(d.minutes - actual) / actual)
        self.adopt_new_parts(uid)

    def chance(self, t: dict, planned: int, n_day: int) -> float:
        o = t["obstacle"]
        if o == "none":
            return 0.90
        if o == "time":
            return self.m["time_big"] if planned >= 60 else 0.85
        if o == "unclear":
            return 0.85 if t["shrunk"] else self.m["unclear"]
        if o == "conflict":
            return 0.10 if n_day < t["first_due"] + self.m["conflict_days"] else 0.90
        if o == "blocked":
            return 0.05 if n_day < t["first_due"] + self.m["blocked_days"] else 0.90
        return 0.60 if t["lowered"] else 0.40          # priority

    def live_day(self, name: str, n_day: int) -> None:
        uid = self.users[name]
        room = USERS[name]["capacity"]
        tasks = db.get_tasks_for_date(self.conn, uid, day(n_day))
        for row in tasks:
            if row["status"] not in ("pending", "deferred"):
                continue
            tid = row["task_id"]
            t = self.truth[tid]
            planned = row["estimated_minutes"] or 30
            true_now = t["true"] if not t["shrunk"] else min(t["true"], round(planned * 1.2))
            root = self.lineage[tid]
            ok = true_now <= room and draw(self.lineage[tid], tid, n_day) < self.chance(
                t, planned, n_day)
            if ok:
                room -= true_now
                db.complete_task(self.conn, uid, tid, true_now)
                if t["shrunk"] and true_now < t["true"]:    # the rest of a first step
                    rest = db.add_task(self.conn, uid, row["title"] + " (rest)",
                                       day(n_day + 1), max(5, round((t["true"] - true_now)
                                                                    / OPTIMISM)))
                    self.truth[rest] = {**t, "true": t["true"] - true_now, "shrunk": False,
                                        "obstacle": "none" if t["obstacle"] == "unclear"
                                        else t["obstacle"]}
                    self.lineage[rest] = root
                    self.open_parts[root].add(rest)
                self.open_parts[root].discard(tid)
                if not self.open_parts[root] and root in self.first_deferral:
                    self.done_day.setdefault(root, n_day)
                elif not self.open_parts[root]:
                    self.done_day.setdefault(root, n_day)
            else:
                reason = t["obstacle"] if t["obstacle"] != "none" else "time"
                if true_now > room:
                    reason = "time"
                db.defer_task(self.conn, uid, tid, day(n_day + 1), reason=reason)
                self.first_deferral.setdefault(root, n_day)
                self.misses[root] = self.misses.get(root, 0) + 1

    def run(self) -> dict:
        for n in range(DAYS + TAIL):
            for name in USERS:
                if n < DAYS:
                    for k in range(1 + int(draw(name, n, "count") * 3)):   # 1-3 new tasks
                        self.add(name, n, k)
                self.plan(name, n)
            for name in USERS:
                self.live_day(name, n + 1)
        deferred = [r for r, d0 in self.first_deferral.items() if d0 < DAYS]
        in_7 = [r for r in deferred if r in self.done_day
                and self.done_day[r] - self.first_deferral[r] <= 7]
        return {"arm": self.arm, "tasks": len(self.open_parts),
                "deferred_tasks": len(deferred),
                "deferred_done_within_7_days": round(len(in_7) / len(deferred), 3)
                if deferred else None,
                "repeat_deferrals_per_deferred_task": round(
                    mean(self.misses[r] for r in deferred), 2) if deferred else None,
                "all_tasks_done": round(len(self.done_day) / len(self.open_parts), 3),
                "planned_vs_actual_error": round(mean(self.minute_errors), 3),
                "max_planning_seconds": round(max(self.plan_seconds), 3),
                "suggestion_acceptance": "not measurable (every plan accepted by design)"}


def compare(model: str) -> dict:
    with contextlib.redirect_stdout(io.StringIO()):
        base = World("baseline", retriever=False, model=model).run()
        tot = World("tot", retriever=True, model=model).run()
    estimates.use_retriever(None)
    gain = round((tot["deferred_done_within_7_days"] - base["deferred_done_within_7_days"])
                 * 100, 1)
    return {"behaviour_model": {model: MODELS[model]}, "baseline": base,
            "tot_plus_retrieval": tot, "gain_percentage_points": gain,
            "repeat_deferrals_change": round(tot["repeat_deferrals_per_deferred_task"]
                                             - base["repeat_deferrals_per_deferred_task"], 2),
            "target_points": 15, "met": gain >= 15 and tot["max_planning_seconds"] < 60}


def main() -> None:
    result = {"assumptions": "see the docstring of app/simulate_weeks.py",
              "runs": [compare("easy"), compare("persistent")]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "simulate_weeks.json").write_text(json.dumps(result, indent=1))
    for r in result["runs"]:
        b, t = r["baseline"], r["tot_plus_retrieval"]
        print(f"{list(r['behaviour_model'])[0]:10}  deferred done in 7 days: baseline "
              f"{b['deferred_done_within_7_days']:.0%} ({b['deferred_tasks']} deferred), ToT "
              f"{t['deferred_done_within_7_days']:.0%} ({t['deferred_tasks']}) -> "
              f"{r['gain_percentage_points']:+} points | repeat deferrals {b['repeat_deferrals_per_deferred_task']}"
              f" vs {t['repeat_deferrals_per_deferred_task']} | all done {b['all_tasks_done']:.0%} vs "
              f"{t['all_tasks_done']:.0%} | planning max {t['max_planning_seconds']} s | "
              f"target met: {r['met']}")


if __name__ == "__main__":
    main()
