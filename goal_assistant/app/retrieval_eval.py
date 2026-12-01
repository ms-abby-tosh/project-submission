"""Retrieval evaluation (Checkpoint 3.1 targets, 3.1 TA feedback, 4.1 promise).

    python -m app.retrieval_eval

1. Strategy relevance (3.1): "a suitable strategy appears in the top 3 for at
   least 80% of 30 synthetic deferral scenarios".
2. The similarity cutoff (3.1 feedback; 4.1: "validated on a hand-labelled set
   of 30 queries by testing cutoffs from 0.3 to 0.7 and choosing the best
   hit@3"), for strategies AND for similar past tasks, with precision and the
   "no good match -> generic fallback" rate.
3. Duration estimates (3.1): "after two weeks, retrieval-based estimates
   average within 25% of actual time, compared against the user's own
   estimates": a simulated two weeks for three synthetic users.
Free and offline (the embedding model runs locally). Results: docs/eval/.
"""

import json
import random
from pathlib import Path
from statistics import mean, median

from app import db
from app.retrieval import Retriever
from app.retrieval_cases import ESTIMATE_USERS, HISTORY, HISTORY_CASES, STRATEGY_CASES

CUTOFFS = [0.0, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7]
OUT = Path(__file__).resolve().parent.parent / "docs" / "eval"
MIN_SIMILAR = 3            # 3.1: fewer than 3 similar -> no history estimate


def strategy_sweep(r: Retriever) -> list[dict]:
    rows = []
    for cut in CUTOFFS:
        r.lookups = r.fallbacks = 0
        hits = pure = returned = relevant_returned = 0
        for title, pattern, good in STRATEGY_CASES:
            got = r.strategies(title, pattern, threshold=cut)
            ids = {g["intervention_id"] for g in got}
            real = [g for g in got if not g["fallback"]]
            hits += bool(ids & good)                         # what the user is shown
            pure += any(g["intervention_id"] in good for g in real)
            returned += len(real)
            relevant_returned += sum(g["intervention_id"] in good for g in real)
        n = len(STRATEGY_CASES)
        rows.append({"cutoff": cut, "hit_at_3": round(hits / n, 3),
                     "hit_at_3_retrieval_only": round(pure / n, 3),
                     "precision": round(relevant_returned / returned, 3) if returned else None,
                     "fallback_rate": r.fallback_rate})
    return rows


def history_sweep(conn, r: Retriever, uid: int) -> list[dict]:
    rows = []
    for cut in CUTOFFS:
        tp = fp = fn = clean_none = 0
        none_cases = 0
        for title, good in HISTORY_CASES:
            got = {g["title"] for g in r.similar_tasks(uid, title, threshold=cut)}
            tp += len(got & good)
            fp += len(got - good)
            fn += len(good - got)
            if not good:
                none_cases += 1
                clean_none += not got
        p = tp / (tp + fp) if tp + fp else 1.0
        rec = tp / (tp + fn) if tp + fn else 1.0
        rows.append({"cutoff": cut, "precision": round(p, 3), "recall": round(rec, 3),
                     "f1": round(2 * p * rec / (p + rec), 3) if p + rec else 0.0,
                     "no_match_cases_correct": f"{clean_none}/{none_cases}"})
    return rows


def best(rows: list[dict], key: str, min_precision: float = 0.0) -> dict:
    ok = [r for r in rows if r["cutoff"] >= 0.3 and (r["precision"] or 0) >= min_precision]
    return max(ok, key=lambda r: (r[key], r["cutoff"]))      # ties -> stricter cutoff


def estimate_study(cutoff: float, seed: int = 3) -> dict:
    """Two simulated weeks: does history (similar tasks) beat the user's own
    optimistic estimates? Measured on week 2, once there is history."""
    rng = random.Random(seed)
    conn = db.connect(":memory:")
    r = Retriever(conn, threshold=cutoff)
    errs = {"own": [], "same_title": [], "retrieval": []}
    used = {"same_title": 0, "retrieval": 0}
    for u in ESTIMATE_USERS:
        uid = db.add_user(conn, u["name"])
        for day in range(14):
            for titles, true in u["kinds"].values():
                title = rng.choice(titles)
                actual = max(5, round(true * rng.uniform(0.85, 1.15)))
                own = max(5, round(true * u["optimism"] / 5) * 5)
                if day >= 7:                                  # week 2: measure
                    same = [row["actual_minutes"] for row in conn.execute(
                        "SELECT actual_minutes FROM tasks WHERE user_id = ? AND title = ? "
                        "COLLATE NOCASE AND status = 'completed'", (uid, title))]
                    sim = [s["actual_minutes"] for s in r.similar_tasks(uid, title, k=5)]
                    st = median(same) if len(same) >= MIN_SIMILAR else own
                    rt = median(sim) if len(sim) >= MIN_SIMILAR else own
                    used["same_title"] += len(same) >= MIN_SIMILAR
                    used["retrieval"] += len(sim) >= MIN_SIMILAR
                    for k, est in (("own", own), ("same_title", st), ("retrieval", rt)):
                        errs[k].append(abs(est - actual) / actual)
                tid = db.add_task(conn, uid, title, "2026-11-01", own)
                db.complete_task(conn, uid, tid, actual)
    n = len(errs["own"])
    return {"cutoff": cutoff, "tasks_measured": n,
            "mean_error": {k: round(mean(v), 3) for k, v in errs.items()},
            "within_25pct": {k: f"{sum(e <= 0.25 for e in v)}/{n}" for k, v in errs.items()},
            "history_used": {k: f"{v}/{n}" for k, v in used.items()}}


def main() -> None:
    conn = db.connect(":memory:")
    uid = db.add_user(conn, "EvalUser")
    for title, minutes in HISTORY:
        tid = db.add_task(conn, uid, title, "2026-11-01", 30)
        db.complete_task(conn, uid, tid, minutes)
    r = Retriever(conn)
    strat = strategy_sweep(r)
    hist = history_sweep(conn, r, uid)
    # Strategies: compare the 4.1 range (0.3-0.7, best hit@3 shown) with no cutoff.
    s_in_range = best(strat, "hit_at_3")
    s_best = max(strat, key=lambda x: (x["hit_at_3_retrieval_only"], x["hit_at_3"]))
    h_best = best(hist, "f1")
    est = estimate_study(h_best["cutoff"])
    result = {"strategy_sweep": strat, "history_sweep": hist,
              "chosen": {"strategy_cutoff": s_best, "strategy_best_in_0.3_0.7": s_in_range,
                         "history_cutoff": h_best},
              "at_3_1_cutoff_0.5": {"strategy": next(x for x in strat if x["cutoff"] == 0.5),
                                    "history": next(x for x in hist if x["cutoff"] == 0.5)},
              "estimates": est}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "retrieval_eval.json").write_text(json.dumps(result, indent=1))
    print("Strategies (30 scenarios): cutoff, hit@3 shown, hit@3 retrieval only, precision, fallback")
    for x in strat:
        print(f"  {x['cutoff']:.2f}  {x['hit_at_3']:.2f}  {x['hit_at_3_retrieval_only']:.2f}  "
              f"{x['precision']}  {x['fallback_rate']}")
    print("Similar tasks (30 queries): cutoff, precision, recall, f1, no-match cases right")
    for x in hist:
        print(f"  {x['cutoff']:.2f}  {x['precision']:.2f}  {x['recall']:.2f}  {x['f1']:.2f}  "
              f"{x['no_match_cases_correct']}")
    print("chosen:", json.dumps(result["chosen"]))
    print("estimates:", json.dumps(est))


if __name__ == "__main__":
    main()
