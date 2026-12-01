"""Database layer for Goal Assistant.

The database is the single source of truth. The LLM never "remembers"
facts; it always asks this layer.
"""

import sqlite3
import uuid
from datetime import date, timedelta

from app.text import fmt_day

# The table definitions. "IF NOT EXISTS" means running this twice is safe.
TASK_EVENTS_SQL = """CREATE TABLE IF NOT EXISTS task_events (
    event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(task_id),
    user_id    INTEGER NOT NULL REFERENCES users(user_id),
    event_type TEXT NOT NULL
               CHECK (event_type IN ('created', 'completed', 'deferred', 'cancelled',
                                     'updated', 'split', 'undone')),
    reason     TEXT,   -- for deferrals: see REASON_LABELS, 'unspecified' or 'capacity'
    details    TEXT,   -- e.g. 'moved 2026-11-17 -> 2026-11-18', 'priority normal -> low'
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    batch      TEXT,   -- events of ONE change (e.g. an accepted plan) share a batch: undone together
    undoes     INTEGER REFERENCES task_events(event_id)   -- for 'undone' events (6.1 undo)
);"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,  -- "alex" = "Alex"
    daily_capacity_minutes INTEGER NOT NULL DEFAULT 240   -- 4 h per day
               CHECK (daily_capacity_minutes > 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS goals (
    goal_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(user_id),
    title       TEXT NOT NULL,
    description TEXT,
    status      TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'completed', 'archived')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL REFERENCES users(user_id),
    goal_id           INTEGER REFERENCES goals(goal_id),     -- optional
    title             TEXT NOT NULL,
    due_date          TEXT NOT NULL,                         -- 'YYYY-MM-DD'
    estimated_minutes INTEGER CHECK (estimated_minutes > 0), -- may be unknown
    actual_minutes    INTEGER CHECK (actual_minutes > 0),
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'completed', 'deferred', 'cancelled')),
    deferred_count    INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    completed_at      TEXT,
    priority          TEXT NOT NULL DEFAULT 'normal'
                      CHECK (priority IN ('high', 'normal', 'low')),
    deadline          TEXT                                   -- optional 'YYYY-MM-DD'
);

-- The diary: one row for every change to a task. Never edited, only added to.
CREATE TABLE IF NOT EXISTS task_events (
    event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(task_id),
    user_id    INTEGER NOT NULL REFERENCES users(user_id),
    event_type TEXT NOT NULL
               CHECK (event_type IN ('created', 'completed', 'deferred', 'cancelled',
                                     'updated', 'split', 'undone')),
    reason     TEXT,   -- for deferrals: see REASON_LABELS, 'unspecified' or 'capacity'
    details    TEXT,   -- e.g. 'moved 2026-11-17 -> 2026-11-18', 'priority normal -> low'
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    batch      TEXT,   -- events of ONE change (e.g. an accepted plan) share a batch: undone together
    undoes     INTEGER REFERENCES task_events(event_id)   -- for 'undone' events (6.1 undo)
);

-- One per user per day (Checkpoint 2.1: "how did today feel?" rating).
-- The numbers are a SNAPSHOT taken when the day is rated, so later
-- deferrals moving tasks to other days don't rewrite this day's record.
CREATE TABLE IF NOT EXISTS daily_reviews (
    review_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL REFERENCES users(user_id),
    review_date       TEXT NOT NULL,
    rating            INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    note              TEXT,
    completed_count   INTEGER NOT NULL,
    open_count        INTEGER NOT NULL,
    estimated_minutes INTEGER NOT NULL,  -- for completed tasks with both times
    actual_minutes    INTEGER NOT NULL,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, review_date)
);

-- Checkpoint 6.1 runtime monitoring: rejected actions and cross-user attempts.
-- Only the developer reads this (python -m app.security_report), never household users.
CREATE TABLE IF NOT EXISTS security_log (
    log_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    user_id    INTEGER REFERENCES users(user_id),   -- session user; NULL if nobody
    kind       TEXT NOT NULL CHECK (kind IN ('no_user', 'unknown_name', 'not_found',
                                             'cross_user', 'rejected', 'not_understood')),
    command    TEXT,     -- what was typed (shortened)
    detail     TEXT
);

-- Checkpoint 6.1 runtime monitoring for plain-language turns (Milestone 4d):
-- one row per message sent to the model path. Deliberately NO text: what
-- people typed (possibly sensitive) is not kept here.
CREATE TABLE IF NOT EXISTS llm_log (
    log_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    user_id       INTEGER REFERENCES users(user_id),
    model         TEXT,
    outcome       TEXT NOT NULL CHECK (outcome IN ('ok', 'held', 'fallback', 'limit',
                      'tone_fixed', 'tone_fallback', 'sensitive_distress',
                      'sensitive_health', 'sensitive_money')),
    model_calls   INTEGER NOT NULL DEFAULT 0,
    tool_calls    INTEGER NOT NULL DEFAULT 0,
    seconds       REAL NOT NULL DEFAULT 0,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL NOT NULL DEFAULT 0
);

-- Checkpoint 1.1 "daily plans": one per user per planned day, written only
-- when the user ACCEPTS a plan (4.1 / 6.1). Re-planning the same day replaces it.
CREATE TABLE IF NOT EXISTS daily_plans (
    plan_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(user_id),
    plan_date       TEXT NOT NULL,
    capacity        INTEGER NOT NULL,
    budget          INTEGER NOT NULL,
    planned_minutes INTEGER NOT NULL,
    rating_used     INTEGER,          -- today's rating, if it made the day lighter
    planned_count   INTEGER NOT NULL,
    moved_count     INTEGER NOT NULL,
    split_count     INTEGER NOT NULL,
    accepted_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, plan_date)
);

-- Checkpoint 2.1 hierarchy level "weekly target"; scored by the 4.1 planner.
-- At most one target per goal. Progress is never stored: it is always
-- counted from completed tasks, so it can't drift out of date.
CREATE TABLE IF NOT EXISTS weekly_targets (
    target_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(user_id),
    goal_id    INTEGER NOT NULL UNIQUE REFERENCES goals(goal_id),
    kind       TEXT NOT NULL CHECK (kind IN ('times', 'minutes')),
    amount     INTEGER NOT NULL CHECK (amount > 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Checkpoint 4.1: "each branch is stored with a branch_id and parent_id".
-- One row per branch the Tree-of-Thought planner explored (kept or pruned),
-- written by the MCP state server, never by an agent. Scratch state for the
-- demo and debugging: no task is changed until the user accepts a plan.
CREATE TABLE IF NOT EXISTS tot_branches (
    row_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT NOT NULL,            -- one evening planning run
    session_id TEXT NOT NULL,            -- 5.1: messages tagged with session_id
    user_id    INTEGER NOT NULL REFERENCES users(user_id),
    branch_id  INTEGER NOT NULL,
    parent_id  INTEGER,                  -- NULL = the empty root plan
    depth      INTEGER NOT NULL,
    task_id    INTEGER NOT NULL REFERENCES tasks(task_id),
    action     TEXT NOT NULL,
    minutes    INTEGER NOT NULL,
    score      REAL NOT NULL,
    kept       INTEGER NOT NULL CHECK (kept IN (0, 1)),   -- stayed in the beam?
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (run_id, branch_id)
);

-- Checkpoint 6.1 monitoring and the 4.1 / 5.1 feedback ("log calls used,
-- latency and the fallback rate"): one row per Tree-of-Thought planning run.
-- Numbers only, no text.
CREATE TABLE IF NOT EXISTS tot_runs (
    run_id         TEXT PRIMARY KEY,
    user_id        INTEGER NOT NULL REFERENCES users(user_id),
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    status         TEXT NOT NULL CHECK (status IN ('ok', 'budget', 'fallback')),
    model_calls    INTEGER NOT NULL,
    planner_calls  INTEGER NOT NULL,
    reviewer_calls INTEGER NOT NULL,
    coach_calls    INTEGER NOT NULL,
    seconds        REAL NOT NULL,
    branches       INTEGER NOT NULL,
    cost_usd       REAL NOT NULL DEFAULT 0
);

-- Milestone 8 (1.1 "a calendar data source (synthetic test calendars)"): events
-- imported READ-ONLY from a user's .ics file, stored in their local time.
CREATE TABLE IF NOT EXISTS calendar_events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(user_id),
    source      TEXT NOT NULL,                 -- the .ics file it came from
    title       TEXT NOT NULL,
    start_local TEXT NOT NULL,                 -- 'YYYY-MM-DD HH:MM'
    end_local   TEXT NOT NULL,
    all_day     INTEGER NOT NULL DEFAULT 0 CHECK (all_day IN (0, 1))
);

-- Checkpoint 1.1 "Clock and scheduler: each user's timezone, morning briefing time,
-- and evening review time". One row per notice posted, so each is posted once a
-- day; shown_at is set when the user identifies and sees it.
CREATE TABLE IF NOT EXISTS scheduled_notices (
    notice_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(user_id),
    kind       TEXT NOT NULL CHECK (kind IN ('briefing', 'review')),
    local_date TEXT NOT NULL,
    posted_at  TEXT NOT NULL DEFAULT (datetime('now')),
    shown_at   TEXT,
    UNIQUE (user_id, kind, local_date)
);

-- Checkpoint 2.1 goal hierarchy: "goal, objective, milestone, weekly target,
-- daily task". A milestone's progress is never stored: it is counted from the
-- tasks linked to it (tasks.milestone_id), like weekly targets.
CREATE TABLE IF NOT EXISTS objectives (
    objective_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(user_id),
    goal_id      INTEGER NOT NULL REFERENCES goals(goal_id),
    title        TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS milestones (
    milestone_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(user_id),
    objective_id INTEGER NOT NULL REFERENCES objectives(objective_id),
    title        TEXT NOT NULL,
    due_date     TEXT,                    -- optional 'by' date
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Checkpoint 6.1: "any isolation alert pauses the feature for developer review".
-- One row per model-driven feature that is paused; resumed_at is set by the
-- developer (python -m app.security_report --resume <feature>).
CREATE TABLE IF NOT EXISTS feature_pauses (
    pause_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    feature    TEXT NOT NULL CHECK (feature IN ('plain_language', 'planning_agents')),
    paused_at  TEXT NOT NULL DEFAULT (datetime('now')),
    reason     TEXT NOT NULL,
    resumed_at TEXT
);

-- Checkpoint 4.1 / 3.1 feedback: "intervention_id logged so outcomes can be
-- measured". One row per task in an ACCEPTED plan; the outcome is never
-- stored, it is worked out from the task (completed within 7 days or not).
CREATE TABLE IF NOT EXISTS tot_interventions (
    row_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(user_id),
    task_id         INTEGER NOT NULL REFERENCES tasks(task_id),
    plan_date       TEXT NOT NULL,
    action          TEXT NOT NULL,
    reason          TEXT NOT NULL,        -- the latest deferral reason, or 'none'
    intervention_id TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect(db_path: str = "goal_assistant.db",
            shared: bool = False) -> sqlite3.Connection:
    """Open (or create) the database file and make sure tables exist.
    shared=True lets the web server's threads use it (they take turns: app/web.py
    serves one request at a time under a lock)."""
    conn = sqlite3.connect(db_path, check_same_thread=not shared)
    conn.row_factory = sqlite3.Row      # lets us read columns by name: row["name"]
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


# ---------- Migrations: upgrade databases created by older versions ----------

def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def migrate(conn: sqlite3.Connection) -> None:
    """Bring an older database up to the current layout, keeping all data.
    Safe to run every time: each change is only made if it's missing."""
    # 0. Milestone 7 (1.1 scheduler): each user's time zone and times
    ucols = _columns(conn, "users")
    with conn:
        if "timezone" not in ucols:
            conn.execute("ALTER TABLE users ADD COLUMN timezone TEXT NOT NULL DEFAULT 'UTC'")
        if "briefing_time" not in ucols:
            conn.execute("ALTER TABLE users ADD COLUMN briefing_time TEXT NOT NULL "
                         "DEFAULT '07:30'")
        if "review_time" not in ucols:
            conn.execute("ALTER TABLE users ADD COLUMN review_time TEXT NOT NULL "
                         "DEFAULT '21:00'")

    # 1. Milestone 2 step 5a: priority and deadline on tasks
    cols = _columns(conn, "tasks")
    with conn:
        if "priority" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN priority TEXT NOT NULL "
                         "DEFAULT 'normal' CHECK (priority IN ('high', 'normal', 'low'))")
        if "deadline" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN deadline TEXT")
        if "milestone_id" not in cols:     # 2.1 goal hierarchy
            conn.execute("ALTER TABLE tasks ADD COLUMN milestone_id INTEGER "
                         "REFERENCES milestones(milestone_id)")

    # 2. New event types ('updated', 'split'). SQLite can't edit a CHECK rule,
    #    so the table is rebuilt: rename old -> create new -> copy rows -> drop old.
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'task_events'"
                       ).fetchone()["sql"]
    if "'undone'" not in sql:      # 'split' (M2) and 'undone' + batch/undoes (6.1 undo)
        with conn:
            conn.execute("ALTER TABLE task_events RENAME TO task_events_old")
            conn.execute(TASK_EVENTS_SQL)
            conn.execute("INSERT INTO task_events (event_id, task_id, user_id, event_type, "
                         "reason, details, created_at) SELECT event_id, task_id, user_id, "
                         "event_type, reason, details, created_at FROM task_events_old")
            conn.execute("DROP TABLE task_events_old")


def add_user(conn: sqlite3.Connection, name: str) -> int:
    """Create a user and return their new user_id."""
    name = name.strip()
    if not name:
        raise ValueError("Name cannot be empty.")
    cur = conn.execute("INSERT INTO users (name) VALUES (?)", (name,))
    conn.commit()
    assert cur.lastrowid is not None
    return cur.lastrowid


def list_users(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return all users, oldest first."""
    return conn.execute("SELECT user_id, name FROM users ORDER BY user_id").fetchall()


def get_user_by_name(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    """Find a user by name (any capitalisation). Returns None if not found."""
    return conn.execute(
        "SELECT user_id, name FROM users WHERE name = ?", (name.strip(),)
    ).fetchone()


def get_daily_capacity(conn: sqlite3.Connection, user_id: int) -> int:
    """How many minutes this user has available for tasks each day."""
    row = conn.execute(
        "SELECT daily_capacity_minutes FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()
    if row is None:
        raise LookupError("User not found.")
    return row["daily_capacity_minutes"]


def set_daily_capacity(conn: sqlite3.Connection, user_id: int, minutes: int) -> None:
    if minutes <= 0:
        raise ValueError("Capacity must be more than 0 minutes.")
    with conn:
        conn.execute("UPDATE users SET daily_capacity_minutes = ? WHERE user_id = ?",
                     (minutes, user_id))


# ---------- Goals ----------
# Every goal function takes user_id. There is deliberately NO "get all goals".

def add_goal(conn: sqlite3.Connection, user_id: int, title: str,
             description: str | None = None) -> int:
    """Create a goal owned by user_id and return its goal_id."""
    title = title.strip()
    if not title:
        raise ValueError("Goal title cannot be empty.")
    cur = conn.execute(
        "INSERT INTO goals (user_id, title, description) VALUES (?, ?, ?)",
        (user_id, title, description),
    )
    conn.commit()
    assert cur.lastrowid is not None
    return cur.lastrowid


def get_goals(conn: sqlite3.Connection, user_id: int,
              status: str = "active") -> list[sqlite3.Row]:
    """Return this user's goals with the given status. Never anyone else's."""
    return conn.execute(
        "SELECT goal_id, title, description, status FROM goals "
        "WHERE user_id = ? AND status = ? ORDER BY goal_id",
        (user_id, status),
    ).fetchall()


# ---------- Tasks ----------

# The TA asked us to tell deferral reasons apart instead of assuming low motivation.
# Wording follows Checkpoint 2.1 (time, priority, conflict, blocked) and the
# 3.1 example ("not sure where to start" = unclear). "other" is a safety net.
REASON_LABELS = {
    "time": "not enough time",
    "priority": "lower priority now",
    "conflict": "scheduling conflict",
    "blocked": "waiting on something or someone",
    "unclear": "not sure where to start",
    "other": "none of these",
}
USER_DEFER_REASONS = tuple(REASON_LABELS)
# "unspecified" is used only by bulk carry-forward, so later analysis knows
# "we don't know why" rather than mistaking it for a real reason.
# "capacity" is used only by the planner (Checkpoint 4.1): the day was full.
DEFER_REASONS = set(USER_DEFER_REASONS) | {"unspecified", "capacity"}


def _check_date(value: str) -> str:
    """Make sure a date looks like 'YYYY-MM-DD'. Raises ValueError if not."""
    date.fromisoformat(value)
    return value


def _log_event(conn, user_id, task_id, event_type, reason=None, details=None,
               batch=None, undoes=None):
    conn.execute(
        "INSERT INTO task_events (task_id, user_id, event_type, reason, details, batch, undoes) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (task_id, user_id, event_type, reason, details, batch, undoes),
    )


class CrossUserError(LookupError):
    """The record exists but belongs to someone else (an isolation alert).

    The message is IDENTICAL to a plain 'not found', so the user learns nothing.
    Only the security log (developer view) records what really happened.
    """

    def __init__(self, message: str, table: str, record_id: int):
        super().__init__(message)
        self.table, self.record_id = table, record_id


def _not_found(conn: sqlite3.Connection, table: str, id_col: str,
               record_id: int, label: str) -> LookupError:
    """Build the right 'not found' error: CrossUserError if someone else owns it."""
    owned_by_someone = conn.execute(
        f"SELECT 1 FROM {table} WHERE {id_col} = ?", (record_id,)).fetchone()
    if owned_by_someone:
        return CrossUserError(f"{label} not found.", table, record_id)
    return LookupError(f"{label} not found.")


def _get_owned_task(conn, user_id: int, task_id: int) -> sqlite3.Row:
    """Fetch a task ONLY if it belongs to user_id.

    Someone else's task gives the same message as a missing one, so we never
    reveal that another user's task exists.
    """
    row = conn.execute(
        "SELECT * FROM tasks WHERE task_id = ? AND user_id = ?", (task_id, user_id)
    ).fetchone()
    if row is None:
        raise _not_found(conn, "tasks", "task_id", task_id, "Task")
    return row


PRIORITIES = ("high", "normal", "low")


def _check_deadline(due_date: str, deadline: str | None) -> None:
    if deadline is None:
        return
    _check_date(deadline)
    if deadline < due_date:
        raise ValueError("The deadline is before the day the task is planned for.")


def add_task(conn: sqlite3.Connection, user_id: int, title: str, due_date: str,
             estimated_minutes: int | None = None,
             goal_id: int | None = None,
             priority: str = "normal",
             deadline: str | None = None) -> int:
    """Create a task for user_id and log a 'created' event. Returns task_id."""
    title = title.strip()
    if not title:
        raise ValueError("Task title cannot be empty.")
    _check_date(due_date)
    if priority not in PRIORITIES:
        raise ValueError(f"Priority must be one of: {', '.join(PRIORITIES)}.")
    _check_deadline(due_date, deadline)
    if goal_id is not None:
        get_goal(conn, user_id, goal_id)          # ownership check

    with conn:  # transaction: the task and its 'created' event are saved together
        cur = conn.execute(
            "INSERT INTO tasks (user_id, goal_id, title, due_date, estimated_minutes, "
            "priority, deadline) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, goal_id, title, due_date, estimated_minutes, priority, deadline),
        )
        task_id = cur.lastrowid
        assert task_id is not None
        _log_event(conn, user_id, task_id, "created")
    return task_id


def get_tasks_for_date(conn: sqlite3.Connection, user_id: int,
                       due_date: str) -> list[sqlite3.Row]:
    """This user's open tasks (pending or deferred) due on a given day."""
    _check_date(due_date)
    return conn.execute(
        "SELECT * FROM tasks WHERE user_id = ? AND due_date = ? "
        "AND status IN ('pending', 'deferred') ORDER BY task_id",
        (user_id, due_date),
    ).fetchall()


def complete_task(conn: sqlite3.Connection, user_id: int, task_id: int,
                  actual_minutes: int | None = None) -> sqlite3.Row:
    """Mark a task completed. Returns the task as re-read from the database,
    so any confirmation shown to the user reflects what was actually saved."""
    task = _get_owned_task(conn, user_id, task_id)
    if task["status"] not in ("pending", "deferred"):
        raise ValueError(f"Task is already {task['status']}.")

    with conn:
        conn.execute(
            "UPDATE tasks SET status = 'completed', actual_minutes = ?, "
            "completed_at = datetime('now') WHERE task_id = ? AND user_id = ?",
            (actual_minutes, task_id, user_id),
        )
        _log_event(conn, user_id, task_id, "completed")
    return _get_owned_task(conn, user_id, task_id)


def defer_task(conn: sqlite3.Connection, user_id: int, task_id: int,
               new_date: str, reason: str) -> sqlite3.Row:
    """Move a task to a later day, record WHY, and count the deferral."""
    with conn:
        _move_task(conn, user_id, task_id, new_date, reason)
    return _get_owned_task(conn, user_id, task_id)


def _move_task(conn: sqlite3.Connection, user_id: int, task_id: int,
               new_date: str, reason: str, batch: str | None = None) -> None:
    """The checks and SQL for a move, WITHOUT committing, so the caller decides
    whether it is one change or part of a bigger all-or-nothing transaction."""
    if reason not in DEFER_REASONS:
        raise ValueError(f"Reason must be one of {sorted(DEFER_REASONS)}.")
    _check_date(new_date)
    task = _get_owned_task(conn, user_id, task_id)
    if task["status"] not in ("pending", "deferred"):
        raise ValueError(f"Task is already {task['status']}.")
    if new_date <= task["due_date"]:
        raise ValueError("New date must be after the current due date.")
    # Hard check (Checkpoint 4.1): never move a task past its deadline.
    # (If the deadline had already passed, moving it doesn't make that worse.)
    if task["deadline"] and task["due_date"] <= task["deadline"] < new_date:
        raise DeadlineError(task["title"], task["deadline"])

    conn.execute(
        "UPDATE tasks SET status = 'deferred', due_date = ?, "
        "deferred_count = deferred_count + 1 WHERE task_id = ? AND user_id = ?",
        (new_date, task_id, user_id),
    )
    _log_event(conn, user_id, task_id, "deferred", reason,
               f"moved {task['due_date']} -> {new_date}", batch=batch)


class DeadlineError(ValueError):
    """A move would take a task past its deadline."""

    def __init__(self, title: str, deadline: str):
        self.title, self.deadline = title, deadline
        super().__init__(f"'{title}' has a deadline of {fmt_day(deadline)}, so I didn't move it "
                         "past that. You can change it with 'deadline N <day>' "
                         "(or 'deadline N off'), or cancel the task.")


def _update_task(conn: sqlite3.Connection, user_id: int, task_id: int,
                 column: str, value, details: str) -> sqlite3.Row:
    with conn:
        conn.execute(f"UPDATE tasks SET {column} = ? WHERE task_id = ? AND user_id = ?",
                     (value, task_id, user_id))
        _log_event(conn, user_id, task_id, "updated", details=details)
    return _get_owned_task(conn, user_id, task_id)


def set_priority(conn: sqlite3.Connection, user_id: int, task_id: int,
                 priority: str) -> sqlite3.Row:
    if priority not in PRIORITIES:
        raise ValueError(f"Priority must be one of: {', '.join(PRIORITIES)}.")
    task = _get_owned_task(conn, user_id, task_id)
    if task["status"] not in ("pending", "deferred"):
        raise ValueError(f"Task is already {task['status']}.")
    return _update_task(conn, user_id, task_id, "priority", priority,
                        f"priority {task['priority']} -> {priority}")


def set_deadline(conn: sqlite3.Connection, user_id: int, task_id: int,
                 deadline: str | None) -> sqlite3.Row:
    task = _get_owned_task(conn, user_id, task_id)
    if task["status"] not in ("pending", "deferred"):
        raise ValueError(f"Task is already {task['status']}.")
    _check_deadline(task["due_date"], deadline)
    return _update_task(conn, user_id, task_id, "deadline", deadline,
                        f"deadline {task['deadline'] or 'none'} -> {deadline or 'none'}")


def get_task_history(conn: sqlite3.Connection, user_id: int,
                     task_id: int) -> list[sqlite3.Row]:
    """The diary for one of this user's tasks, oldest event first."""
    _get_owned_task(conn, user_id, task_id)  # ownership check
    return conn.execute(
        "SELECT event_type, reason, details, created_at FROM task_events "
        "WHERE task_id = ? AND user_id = ? ORDER BY event_id",
        (task_id, user_id),
    ).fetchall()


def get_overdue_tasks(conn: sqlite3.Connection, user_id: int,
                      today: str) -> list[sqlite3.Row]:
    """This user's tasks from EARLIER days that are still open."""
    _check_date(today)
    return conn.execute(
        "SELECT * FROM tasks WHERE user_id = ? AND due_date < ? "
        "AND status IN ('pending', 'deferred') ORDER BY due_date, task_id",
        (user_id, today),
    ).fetchall()


def get_completed_for_date(conn: sqlite3.Connection, user_id: int,
                           due_date: str) -> list[sqlite3.Row]:
    """This user's tasks due on a given day that are completed."""
    _check_date(due_date)
    return conn.execute(
        "SELECT * FROM tasks WHERE user_id = ? AND due_date = ? "
        "AND status = 'completed' ORDER BY task_id",
        (user_id, due_date),
    ).fetchall()


def get_task(conn: sqlite3.Connection, user_id: int, task_id: int) -> sqlite3.Row:
    """One of this user's tasks (any status). Raises LookupError otherwise."""
    return _get_owned_task(conn, user_id, task_id)


def get_goal(conn: sqlite3.Connection, user_id: int, goal_id: int) -> sqlite3.Row:
    """One of this user's goals. Same 'not found' for missing and other users'."""
    row = conn.execute(
        "SELECT * FROM goals WHERE goal_id = ? AND user_id = ?", (goal_id, user_id)
    ).fetchone()
    if row is None:
        raise _not_found(conn, "goals", "goal_id", goal_id, "Goal")
    return row


def cancel_task(conn: sqlite3.Connection, user_id: int, task_id: int) -> sqlite3.Row:
    """Mark a task cancelled. Nothing is deleted: it stays in the history."""
    task = _get_owned_task(conn, user_id, task_id)
    if task["status"] not in ("pending", "deferred"):
        raise ValueError(f"Task is already {task['status']}.")
    with conn:
        conn.execute(
            "UPDATE tasks SET status = 'cancelled' WHERE task_id = ? AND user_id = ?",
            (task_id, user_id),
        )
        _log_event(conn, user_id, task_id, "cancelled")
    return _get_owned_task(conn, user_id, task_id)



# ---------- Daily reviews ----------

def save_daily_review(conn: sqlite3.Connection, user_id: int, review_date: str,
                      rating: int, note: str | None = None) -> sqlite3.Row:
    """Save (or update) this user's rating for a day, with a snapshot of
    that day's numbers. Returns the saved row, read back."""
    _check_date(review_date)
    if not 1 <= rating <= 5:
        raise ValueError("Rating should be from 1 to 5.")
    note = note.strip() if note and note.strip() else None

    done = get_completed_for_date(conn, user_id, review_date)
    still_open = get_tasks_for_date(conn, user_id, review_date)
    timed = [t for t in done if t["estimated_minutes"] and t["actual_minutes"]]
    est = sum(t["estimated_minutes"] for t in timed)
    act = sum(t["actual_minutes"] for t in timed)

    with conn:
        # "upsert": insert, or update if this user already rated this day
        conn.execute(
            "INSERT INTO daily_reviews (user_id, review_date, rating, note, "
            "completed_count, open_count, estimated_minutes, actual_minutes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (user_id, review_date) DO UPDATE SET "
            "rating = excluded.rating, note = excluded.note, "
            "completed_count = excluded.completed_count, open_count = excluded.open_count, "
            "estimated_minutes = excluded.estimated_minutes, "
            "actual_minutes = excluded.actual_minutes",
            (user_id, review_date, rating, note, len(done), len(still_open), est, act),
        )
    saved = get_daily_review(conn, user_id, review_date)
    assert saved is not None
    return saved


def get_daily_review(conn: sqlite3.Connection, user_id: int,
                     review_date: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM daily_reviews WHERE user_id = ? AND review_date = ?",
        (user_id, review_date),
    ).fetchone()


def get_recent_reviews(conn: sqlite3.Connection, user_id: int,
                       limit: int = 7) -> list[sqlite3.Row]:
    """This user's most recent daily reviews, newest first."""
    return conn.execute(
        "SELECT * FROM daily_reviews WHERE user_id = ? "
        "ORDER BY review_date DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()



# ---------- Weekly targets ----------

TARGET_KINDS = ("times", "minutes")
MAX_TARGET = {"times": 100, "minutes": 7 * 24 * 60}


def set_weekly_target(conn: sqlite3.Connection, user_id: int, goal_id: int,
                      kind: str, amount: int) -> sqlite3.Row:
    """Create or replace the weekly target for one of this user's goals."""
    get_goal(conn, user_id, goal_id)               # ownership check
    if kind not in TARGET_KINDS:
        raise ValueError(f"Target kind must be one of {TARGET_KINDS}.")
    if not 1 <= amount <= MAX_TARGET[kind]:
        raise ValueError(f"Amount should be between 1 and {MAX_TARGET[kind]}.")
    with conn:
        conn.execute(
            "INSERT INTO weekly_targets (user_id, goal_id, kind, amount) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (goal_id) DO UPDATE SET kind = excluded.kind, amount = excluded.amount",
            (user_id, goal_id, kind, amount),
        )
    saved = get_weekly_target(conn, user_id, goal_id)
    assert saved is not None
    return saved


def clear_weekly_target(conn: sqlite3.Connection, user_id: int, goal_id: int) -> bool:
    """Remove a goal's target. Returns False if it had none."""
    get_goal(conn, user_id, goal_id)
    with conn:
        cur = conn.execute("DELETE FROM weekly_targets WHERE goal_id = ? AND user_id = ?",
                           (goal_id, user_id))
    return cur.rowcount > 0


def get_weekly_target(conn: sqlite3.Connection, user_id: int,
                      goal_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT w.*, g.title FROM weekly_targets w JOIN goals g ON g.goal_id = w.goal_id "
        "WHERE w.goal_id = ? AND w.user_id = ?", (goal_id, user_id),
    ).fetchone()


def get_weekly_targets(conn: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    """Targets on this user's ACTIVE goals, in goal order."""
    return conn.execute(
        "SELECT w.*, g.title FROM weekly_targets w JOIN goals g ON g.goal_id = w.goal_id "
        "WHERE w.user_id = ? AND g.status = 'active' ORDER BY g.goal_id", (user_id,),
    ).fetchall()


def get_goal_progress(conn: sqlite3.Connection, user_id: int, goal_id: int,
                      start: str, end: str) -> tuple[int, int]:
    """(completed task count, minutes) for one goal between two dates, inclusive.
    Minutes use the actual time, or the estimate if no actual was given."""
    row = conn.execute(
        "SELECT COUNT(*) AS n, "
        "COALESCE(SUM(COALESCE(actual_minutes, estimated_minutes, 0)), 0) AS m "
        "FROM tasks WHERE user_id = ? AND goal_id = ? AND status = 'completed' "
        "AND due_date BETWEEN ? AND ?",
        (user_id, goal_id, start, end),
    ).fetchone()
    return row["n"], row["m"]



# ---------- Daily plans (apply an accepted plan) ----------

PLAN_ACTIONS = ("keep", "bring", "split", "move", "leave", "shrink", "lower")


def apply_plan(conn: sqlite3.Connection, user_id: int, plan_date: str,
               ops: list[dict], summary: dict) -> sqlite3.Row:
    """Apply an accepted plan in ONE transaction: every change or none.

    Each op is {"action": keep|bring|split|move|leave|shrink|lower, "task_id": int,
                "minutes": int, "later_minutes": int, "new_date": str | None}.
    The same checks as single commands run here too (ownership, deadlines),
    so a bad op makes the whole plan roll back.
    """
    _check_date(plan_date)
    batch = f"plan {plan_date} {uuid.uuid4().hex[:8]}"   # undo reverts the whole plan
    with conn:
        for op in ops:
            task = _get_owned_task(conn, user_id, op["task_id"])
            if task["status"] not in ("pending", "deferred"):
                raise ValueError(f"'{task['title']}' is already {task['status']}.")
            action = op["action"]
            if action not in PLAN_ACTIONS:      # unknown -> the whole plan rolls back
                raise ValueError(f"Unknown plan action {action!r}.")

            if action in ("bring", "split", "shrink") and task["due_date"] < plan_date:
                _move_task(conn, user_id, task["task_id"], plan_date, "unspecified", batch)

            if action == "move":
                _move_task(conn, user_id, task["task_id"], op["new_date"], "capacity", batch)

            elif action == "shrink":            # Tree-of-Thought: a smaller first step
                if not 0 < op["minutes"]:
                    raise ValueError("A first step needs some minutes.")
                conn.execute("UPDATE tasks SET estimated_minutes = ? "
                             "WHERE task_id = ? AND user_id = ?",
                             (op["minutes"], task["task_id"], user_id))
                _log_event(conn, user_id, task["task_id"], "updated",
                           details=f"first step: {op['minutes']} min "
                                   f"(was {task['estimated_minutes'] or 'no estimate'})",
                           batch=batch)

            elif action == "lower":             # Tree-of-Thought: lower priority, later day
                _move_task(conn, user_id, task["task_id"], op["new_date"], "capacity", batch)
                if task["priority"] != "low":
                    conn.execute("UPDATE tasks SET priority = 'low' "
                                 "WHERE task_id = ? AND user_id = ?",
                                 (task["task_id"], user_id))
                    _log_event(conn, user_id, task["task_id"], "updated",
                               details=f"priority {task['priority']} -> low", batch=batch)

            elif action == "split":
                first, later, new_date = op["minutes"], op["later_minutes"], op["new_date"]
                if first <= 0 or later <= 0:
                    raise ValueError("Both parts of a split need some minutes.")
                if task["deadline"] and plan_date <= task["deadline"] < new_date:
                    raise DeadlineError(task["title"], task["deadline"])
                conn.execute("UPDATE tasks SET estimated_minutes = ? "
                             "WHERE task_id = ? AND user_id = ?",
                             (first, task["task_id"], user_id))
                cur = conn.execute(
                    "INSERT INTO tasks (user_id, goal_id, title, due_date, estimated_minutes, "
                    "priority, deadline) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (user_id, task["goal_id"], f"{task['title']} (continued)", new_date,
                     later, task["priority"], task["deadline"]))
                new_id = cur.lastrowid
                assert new_id is not None
                _log_event(conn, user_id, new_id, "created",
                           details=f"continued from task {task['task_id']}", batch=batch)
                _log_event(conn, user_id, task["task_id"], "split",
                           details=f"{first} min on {plan_date}, "
                                   f"{later} min on {new_date} (task {new_id})", batch=batch)

        conn.execute(
            "INSERT INTO daily_plans (user_id, plan_date, capacity, budget, planned_minutes, "
            "rating_used, planned_count, moved_count, split_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (user_id, plan_date) DO UPDATE SET capacity = excluded.capacity, "
            "budget = excluded.budget, planned_minutes = excluded.planned_minutes, "
            "rating_used = excluded.rating_used, planned_count = excluded.planned_count, "
            "moved_count = excluded.moved_count, split_count = excluded.split_count, "
            "accepted_at = datetime('now')",
            (user_id, plan_date, summary["capacity"], summary["budget"],
             summary["planned_minutes"], summary["rating_used"], summary["planned_count"],
             summary["moved_count"], summary["split_count"]))
    saved = get_daily_plan(conn, user_id, plan_date)
    assert saved is not None
    return saved


def get_daily_plan(conn: sqlite3.Connection, user_id: int,
                   plan_date: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM daily_plans WHERE user_id = ? AND plan_date = ?",
                        (user_id, plan_date)).fetchone()


# ---------- Tree-of-Thought state (written only by the MCP state server) ----------

OUTCOME_DAYS = 7     # 3.1 feedback: "completion within 7 days after a deferral"


def save_branches(conn: sqlite3.Connection, user_id: int, run_id: str,
                  session_id: str, branches: list[dict]) -> int:
    """Store the branches of one planning run. Every task_id must be this
    user's (else nothing is saved). Returns how many rows were written."""
    with conn:
        for b in branches:
            _get_owned_task(conn, user_id, int(b["task_id"]))
            conn.execute(
                "INSERT INTO tot_branches (run_id, session_id, user_id, branch_id, parent_id, "
                "depth, task_id, action, minutes, score, kept) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, session_id, user_id, int(b["branch_id"]), b.get("parent_id"),
                 int(b["depth"]), int(b["task_id"]), str(b["action"]), int(b["minutes"]),
                 float(b["score"]), 1 if b["kept"] else 0))
    return len(branches)


def get_branches(conn: sqlite3.Connection, user_id: int, run_id: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM tot_branches WHERE user_id = ? AND run_id = ? "
                        "ORDER BY branch_id", (user_id, run_id)).fetchall()


def log_intervention(conn: sqlite3.Connection, user_id: int, task_id: int,
                     plan_date: str, action: str, reason: str,
                     intervention_id: str) -> None:
    _check_date(plan_date)
    _get_owned_task(conn, user_id, task_id)
    with conn:
        conn.execute("INSERT INTO tot_interventions (user_id, task_id, plan_date, action, "
                     "reason, intervention_id) VALUES (?, ?, ?, ?, ?, ?)",
                     (user_id, task_id, plan_date, action, reason, intervention_id))


def get_success_rates(conn: sqlite3.Connection, user_id: int,
                      today: str) -> dict[tuple[str, str], tuple[int, int]]:
    """(action, reason) -> (done, shown) for THIS user's past interventions.

    done  = the task was completed within OUTCOME_DAYS of its plan date.
    shown = interventions whose outcome is known: completed, or the 7 days are
            over. Ones still inside their window are not counted yet, so a
            fresh suggestion isn't marked a failure too early.
    """
    rows = conn.execute(
        "SELECT i.action, i.reason, i.plan_date, t.status, date(t.completed_at) AS done_on "
        "FROM tot_interventions i JOIN tasks t ON t.task_id = i.task_id "
        "WHERE i.user_id = ? AND t.user_id = ?", (user_id, user_id)).fetchall()
    out: dict[tuple[str, str], tuple[int, int]] = {}
    for r in rows:
        window_end = (date.fromisoformat(r["plan_date"])
                      + timedelta(days=OUTCOME_DAYS)).isoformat()
        done = r["status"] == "completed" and r["done_on"] is not None \
            and r["done_on"] <= window_end
        if not done and today <= window_end:
            continue                       # still inside its window: unknown
        d, s = out.get((r["action"], r["reason"]), (0, 0))
        out[(r["action"], r["reason"])] = (d + done, s + 1)
    return out


def log_tot_run(conn: sqlite3.Connection, user_id: int, run_id: str, status: str,
                stats: dict, seconds: float, cost_usd: float) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO tot_runs (run_id, user_id, status, model_calls, "
            "planner_calls, reviewer_calls, coach_calls, seconds, branches, cost_usd) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, user_id, status, stats.get("model_calls", 0),
             stats.get("planner_calls", 0), stats.get("reviewer_calls", 0),
             stats.get("coach_calls", 0), seconds, stats.get("nodes_generated", 0),
             round(cost_usd, 5)))


# ---------- Goal hierarchy (Checkpoint 2.1): goal > objective > milestone > task ----------

def add_objective(conn: sqlite3.Connection, user_id: int, goal_id: int, title: str) -> int:
    get_goal(conn, user_id, goal_id)                      # ownership check
    title = title.strip()
    if not title:
        raise ValueError("What's the objective? e.g. 'add objective 1 Strong applications'.")
    with conn:
        cur = conn.execute("INSERT INTO objectives (user_id, goal_id, title) VALUES (?, ?, ?)",
                           (user_id, goal_id, title))
    assert cur.lastrowid is not None
    return cur.lastrowid


def get_objective(conn: sqlite3.Connection, user_id: int, objective_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM objectives WHERE objective_id = ? AND user_id = ?",
                       (objective_id, user_id)).fetchone()
    if row is None:
        raise _not_found(conn, "objectives", "objective_id", objective_id, "Objective")
    return row


def get_objectives(conn: sqlite3.Connection, user_id: int, goal_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM objectives WHERE user_id = ? AND goal_id = ? "
                        "ORDER BY objective_id", (user_id, goal_id)).fetchall()


def add_milestone(conn: sqlite3.Connection, user_id: int, objective_id: int, title: str,
                  due_date: str | None = None) -> int:
    get_objective(conn, user_id, objective_id)            # ownership check
    title = title.strip()
    if not title:
        raise ValueError("What's the milestone? e.g. 'add milestone 1 CV updated by friday'.")
    if due_date is not None:
        _check_date(due_date)
    with conn:
        cur = conn.execute("INSERT INTO milestones (user_id, objective_id, title, due_date) "
                           "VALUES (?, ?, ?, ?)", (user_id, objective_id, title, due_date))
    assert cur.lastrowid is not None
    return cur.lastrowid


def get_milestone(conn: sqlite3.Connection, user_id: int, milestone_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT m.*, o.goal_id FROM milestones m JOIN objectives o "
        "ON o.objective_id = m.objective_id AND o.user_id = m.user_id "
        "WHERE m.milestone_id = ? AND m.user_id = ?", (milestone_id, user_id)).fetchone()
    if row is None:
        raise _not_found(conn, "milestones", "milestone_id", milestone_id, "Milestone")
    return row


def get_milestones(conn: sqlite3.Connection, user_id: int,
                   objective_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM milestones WHERE user_id = ? AND objective_id = ? "
                        "ORDER BY milestone_id", (user_id, objective_id)).fetchall()


def milestone_progress(conn: sqlite3.Connection, user_id: int,
                       milestone_id: int) -> tuple[int, int]:
    """(done, total) of the tasks linked to it; cancelled tasks don't count."""
    row = conn.execute(
        "SELECT SUM(status = 'completed') AS done, COUNT(*) AS total FROM tasks "
        "WHERE user_id = ? AND milestone_id = ? AND status != 'cancelled'",
        (user_id, milestone_id)).fetchone()
    return int(row["done"] or 0), int(row["total"] or 0)



# ---------- Schedule (Checkpoint 1.1, Milestone 7) ----------

def set_schedule(conn: sqlite3.Connection, user_id: int, *, timezone: str | None = None,
                 briefing_time: str | None = None, review_time: str | None = None) -> sqlite3.Row:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    import re as _re
    if timezone is not None:
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"I don't know the time zone '{timezone}'. Try e.g. "
                             "'Europe/London' or 'America/New_York'.")
    for t in (briefing_time, review_time):
        if t is not None and not _re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
            raise ValueError("Times are 24-hour HH:MM, e.g. 07:30 or 21:00.")
    with conn:
        for col, val in (("timezone", timezone), ("briefing_time", briefing_time),
                         ("review_time", review_time)):
            if val is not None:
                conn.execute(f"UPDATE users SET {col} = ? WHERE user_id = ?", (val, user_id))
    return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def get_user(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
