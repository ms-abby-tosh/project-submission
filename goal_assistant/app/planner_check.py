"""Live check of the Tree-of-Thought planner with the real Claude agents.

    python -m app.planner_check            # Sarah (the overloaded demo day)
    python -m app.planner_check Alex

Runs on a throwaway in-memory copy of the demo data (nothing is saved),
prints the plan, every branch the search looked at, the Coach notes, and
calls / seconds / cost. About $0.02-0.05 per run.
"""

import contextlib
import io
import sys
from datetime import date

from app import db
from app.seed import seed
from app.session import Session
from app.tot_agents import ClaudeCoach, ClaudePlanner, ClaudeReviewer, total_cost
from app.tot_mcp import plan_run

DEMO_DAY = "2026-11-24"


def main(name: str = "Sarah") -> None:
    conn = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(conn, date.fromisoformat(DEMO_DAY), calendars=True)   # M8: with calendars
    from app.estimates import use_retriever
    from app.retrieval import Retriever
    use_retriever(Retriever(conn))                # 3.1 retrieval on, as in the app
    session = Session(conn)
    session.switch_user(name)
    agents = ClaudePlanner(), ClaudeReviewer(), ClaudeCoach()
    run = plan_run(conn, session, DEMO_DAY, *agents)
    res, st = run.result, run.result.stats
    print(f"{name}: status {res.status} {res.reason}")
    print(f"calls {st['model_calls']} (planner {st['planner_calls']}, reviewer "
          f"{st['reviewer_calls']}, coach {st['coach_calls']}) | {run.timings['total_seconds']} s"
          f" | ${total_cost(*agents)}")
    titles = {t.task_id: t.title for t in run.problem.tasks}
    print("\nBranches explored (kept = stayed in the beam):")
    for b in res.tree:
        print(f"  d{b['depth']} #{b['branch_id']:<3} parent {str(b['parent_id']):4} "
              f"{titles[b['task_id']][:20]:20} {b['action']:14} {b['minutes']:4} min "
              f"score {b['score']:5.2f} {'kept' if b['kept'] else ''}")
    if res.best:
        print(f"\nBest plan (score {res.best.score}): {dict(res.best.parts)}")
        for d in res.best.decisions:
            o = d.option
            print(f"  {d.task.title[:22]:22} {o.action:14} {o.minutes:4} min "
                  f"{o.new_date or '':10} [{o.intervention_id}] fit {d.reason_fit} prog {d.progress}")
            if o.note:
                print(f"      Planner: {o.note}")
            if d.review_note:
                print(f"      Reviewer: {d.review_note}")
    for b in run.briefs.values():
        print(f"\nCoach on '{b['title']}': {b['note'] or '(no note)'}")
        print("  retrieved: " + ", ".join(f"{i['intervention_id']} ({i['similarity']})"
                                          for i in b["interventions"]))
        if b.get("similar_tasks"):
            print("  similar past tasks: " + ", ".join(
                f"{t['title']} {t['actual_minutes']} min" for t in b["similar_tasks"]))


if __name__ == "__main__":
    main(*(sys.argv[1:2] or ["Sarah"]))
