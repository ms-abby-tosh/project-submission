"""How long will a task take?  (Checkpoint 3.1, and TA feedback on 2.1)

3.1: "For missing duration estimates, the agent uses the median actual time
of the most similar past tasks, falling back to a 30-minute default flagged
as a guess when fewer than 3 are similar enough."

"Similar" means the user's most similar completed tasks found by retrieval
(3.1: local MiniLM embeddings, top-5, cosine >= 0.45 after the validation
sweep) when the app has switched retrieval on (use_retriever); otherwise, as in
the tests and before retrieval existed, the SAME TITLE (any capitalisation).

Nothing here is written to the database: the task keeps what the user said.
"""

import sqlite3
from dataclasses import dataclass
from statistics import median

DEFAULT_GUESS_MINUTES = 30   # 3.1
MIN_SIMILAR = 3              # 3.1: "fewer than 3" -> guess
OFF_BY = 0.25                # 3.1 target: estimates within 25% of actual
RECENT_LIMIT = 10            # only look at the latest 10, habits change


@dataclass(frozen=True)
class Estimate:
    minutes: int              # the number to use in totals
    source: str               # "user", "history" or "guess"
    based_on: int = 0         # how many past tasks the history figure uses
    usual: int | None = None  # history median, when the user's own estimate is far off


_retriever = None            # app.retrieval.Retriever, when retrieval is on


def use_retriever(retriever) -> None:
    """Switch meaning-based similarity on (a Retriever) or off (None)."""
    global _retriever
    _retriever = retriever


def retriever_for(conn: sqlite3.Connection):
    """The active Retriever for this database, or None."""
    return _retriever if _retriever is not None and _retriever.conn is conn else None


def similar_actuals(conn: sqlite3.Connection, user_id: int, title: str) -> list[int]:
    """Actual minutes of this user's most similar completed tasks."""
    r = retriever_for(conn)
    if r is not None:
        return [t["actual_minutes"] for t in r.similar_tasks(user_id, title)]
    return same_title_actuals(conn, user_id, title)


def same_title_actuals(conn: sqlite3.Connection, user_id: int, title: str) -> list[int]:
    """Actual minutes of this user's completed tasks with the same title."""
    rows = conn.execute(
        "SELECT actual_minutes FROM tasks WHERE user_id = ? "
        "AND title = ? COLLATE NOCASE AND status = 'completed' "
        "AND actual_minutes IS NOT NULL ORDER BY completed_at DESC, task_id DESC LIMIT ?",
        (user_id, title.strip(), RECENT_LIMIT),
    ).fetchall()
    return [r["actual_minutes"] for r in rows]


def estimate_for(conn: sqlite3.Connection, user_id: int, task: sqlite3.Row) -> Estimate:
    past = similar_actuals(conn, user_id, task["title"])
    usual = round(median(past)) if len(past) >= MIN_SIMILAR else None
    given = task["estimated_minutes"]

    if given:
        # Inaccurate estimate? Keep the user's number, but point out the difference.
        if usual is not None and abs(usual - given) > OFF_BY * usual:
            return Estimate(given, "user", len(past), usual)
        return Estimate(given, "user")
    if usual is not None:
        return Estimate(usual, "history", len(past))
    return Estimate(DEFAULT_GUESS_MINUTES, "guess")
