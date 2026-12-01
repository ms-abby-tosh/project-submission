"""'undo': reverse your most recent change, from the event log (Checkpoint 6.1).

6.1: "Every action is logged as a TaskEvent, so it can be undone."

Rules:
  * Only the session user's own events (user_id from the Session).
  * Only changes from the last 24 hours (UNDO_WINDOW_HOURS).
  * One change = one event, or one BATCH (an accepted plan is one change, so
    'undo' puts the whole plan back).
  * Each event says what changed ("moved 2026-11-24 -> 2026-11-25",
    "priority normal -> low", ...), and undo restores it, but ONLY if the
    task is still exactly as that event left it. If something changed since,
    nothing is touched (all or nothing) and the user is told.
  * The undo is itself recorded ('undone' events pointing at what they undid),
    so history is never erased and nothing is undone twice.
"""

import re
import sqlite3

from app import db
from app.text import fmt_day

UNDOABLE = ("created", "completed", "deferred", "cancelled", "updated", "split")
UNDO_WINDOW_HOURS = 24      # an undo, not time travel: only changes from the last day


class UndoError(Exception):
    pass


def _last_change(conn: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    row = conn.execute(
        "SELECT * FROM task_events e WHERE user_id = ? AND event_type IN "
        f"({','.join('?' * len(UNDOABLE))}) AND created_at >= datetime('now', ?) "
        "AND NOT EXISTS (SELECT 1 FROM task_events u "
        "WHERE u.undoes = e.event_id) ORDER BY event_id DESC LIMIT 1",
        (user_id, *UNDOABLE, f"-{UNDO_WINDOW_HOURS} hours")).fetchone()
    if row is None:
        return []
    if row["batch"] is None:
        return [row]
    return conn.execute(
        "SELECT * FROM task_events e WHERE user_id = ? AND batch = ? AND NOT EXISTS "
        "(SELECT 1 FROM task_events u WHERE u.undoes = e.event_id) ORDER BY event_id DESC",
        (user_id, row["batch"])).fetchall()


def _open_status(task: sqlite3.Row, deferred_count: int) -> str:
    return "deferred" if deferred_count > 0 else "pending"


def _reverse(conn: sqlite3.Connection, user_id: int, e: sqlite3.Row) -> str:
    """Undo ONE event inside the caller's transaction; returns what was done."""
    task = conn.execute("SELECT * FROM tasks WHERE task_id = ? AND user_id = ?",
                        (e["task_id"], user_id)).fetchone()
    if task is None:
        raise UndoError("that task no longer exists")
    title, kind, details = task["title"], e["event_type"], e["details"] or ""

    def update(sql: str, *args) -> None:
        conn.execute(f"UPDATE tasks SET {sql} WHERE task_id = ? AND user_id = ?",
                     (*args, task["task_id"], user_id))

    if kind == "completed":
        if task["status"] != "completed":
            raise UndoError(f"'{title}' is no longer marked done")
        update("status = ?, actual_minutes = NULL, completed_at = NULL",
               _open_status(task, task["deferred_count"]))
        said = f"'{title}' is open again"
    elif kind == "cancelled":
        if task["status"] != "cancelled":
            raise UndoError(f"'{title}' is no longer cancelled")
        update("status = ?", _open_status(task, task["deferred_count"]))
        said = f"'{title}' is back (not cancelled)"
    elif kind == "deferred":
        m = re.fullmatch(r"moved (\S+) -> (\S+)", details)
        if not m:
            raise UndoError("that change can't be undone")
        before, after = m.groups()
        if task["due_date"] != after or task["status"] not in ("pending", "deferred"):
            raise UndoError(f"'{title}' has changed since it was moved")
        count = max(0, task["deferred_count"] - 1)
        update("due_date = ?, deferred_count = ?, status = ?", before, count,
               _open_status(task, count))
        said = f"'{title}' is back on {fmt_day(before)}"
    elif kind == "updated":
        if m := re.fullmatch(r"priority (\w+) -> (\w+)", details):
            if task["priority"] != m[2]:
                raise UndoError(f"'{title}' has a different priority now")
            update("priority = ?", m[1])
            said = f"'{title}' is {m[1]} priority again"
        elif m := re.fullmatch(r"deadline (\S+) -> (\S+)", details):
            old, new = (None if x == "none" else x for x in m.groups())
            if task["deadline"] != new:
                raise UndoError(f"'{title}' has a different deadline now")
            update("deadline = ?", old)
            said = f"'{title}' deadline is {fmt_day(old) if old else 'off'} again"
        elif m := re.fullmatch(r"first step: (\d+) min \(was (.+)\)", details):
            if task["estimated_minutes"] != int(m[1]):
                raise UndoError(f"'{title}' has a different estimate now")
            update("estimated_minutes = ?", None if m[2] == "no estimate" else int(m[2]))
            said = f"'{title}' is the whole task again"
        else:
            raise UndoError("that change can't be undone")
    elif kind == "split":
        m = re.fullmatch(r"(\d+) min on \S+, (\d+) min on \S+ \(task (\d+)\)", details)
        if not m or task["estimated_minutes"] != int(m[1]):
            raise UndoError(f"'{title}' has changed since it was split")
        update("estimated_minutes = ?", int(m[1]) + int(m[2]))
        said = f"'{title}' is one task again"
    elif kind == "created":
        later = conn.execute(
            "SELECT 1 FROM task_events e WHERE task_id = ? AND event_id > ? AND event_type "
            "!= 'undone' AND NOT EXISTS (SELECT 1 FROM task_events u WHERE u.undoes = "
            "e.event_id)", (task["task_id"], e["event_id"])).fetchone()
        if later or task["status"] not in ("pending", "deferred"):
            raise UndoError(f"'{title}' has changed since it was added")
        update("status = 'cancelled'")
        said = f"'{title}' is removed"
    else:
        raise UndoError("that change can't be undone")
    db._log_event(conn, user_id, task["task_id"], "undone",
                  details=f"undid {kind}: {details}"[:200], undoes=e["event_id"])
    return said


def undo_last(conn: sqlite3.Connection, user_id: int) -> str:
    events = _last_change(conn, user_id)
    if not events:
        return "There's nothing to undo from the last 24 hours."
    try:
        with conn:                                    # all or nothing
            done = [_reverse(conn, user_id, e) for e in events]   # newest first
            batch = events[0]["batch"]
            if batch and batch.startswith("plan "):
                plan_date = batch.split()[1]
                conn.execute("DELETE FROM daily_plans WHERE user_id = ? AND plan_date = ?",
                             (user_id, plan_date))
                conn.execute("DELETE FROM tot_interventions WHERE user_id = ? AND "
                             "plan_date = ?", (user_id, plan_date))
    except UndoError as e:
        return f"I couldn't undo that, so nothing was changed: {e}."
    seen, lines = set(), []
    for d in reversed(done):                          # oldest first reads naturally
        if d not in seen:
            seen.add(d)
            lines.append(d)
    head = "Undid the plan: " if events[0]["batch"] else "Undone: "
    return head + "; ".join(lines) + "."
