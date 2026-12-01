"""Time-triggered briefings and reviews (Checkpoint 1.1; Milestone 7).

1.1: "The morning briefing and evening review must happen at each user's
configured time, without the user typing a prompt." and "Clock and scheduler:
each user's timezone, morning briefing time, and evening review time."

Privacy on a shared household computer (6.1 "identity uncertainty: ask 'Who is
this?' first"): the scheduler only POSTS a notice with the person's name, e.g.
"Sarah, your morning briefing is ready. Say 'this is Sarah' to see it." The
briefing itself appears the moment Sarah identifies, with nothing else to type.

  * Each notice is posted at most once per user, kind and LOCAL date.
  * Only within LATE_WINDOW after the set time: a 07:30 briefing is not posted
    at 22:00 just because the app was opened late.
  * "Today" for a user is the date in THEIR time zone.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app import db

LATE_WINDOW = timedelta(hours=3)
CHECK_EVERY_SECONDS = 30
KINDS = {"briefing": ("briefing_time", "morning briefing"),
         "review": ("review_time", "evening review")}


@dataclass(frozen=True)
class Notice:
    user_id: int
    name: str
    kind: str
    local_date: str

    @property
    def text(self) -> str:
        what = KINDS[self.kind][1]
        return f"{self.name}, your {what} is ready. Say 'this is {self.name}' to see it."


def local_now(user: sqlite3.Row, now_utc: datetime) -> datetime:
    return now_utc.astimezone(ZoneInfo(user["timezone"]))


def user_today(conn: sqlite3.Connection, user_id: int, now_utc: datetime | None = None) -> str:
    now_utc = now_utc or datetime.now(timezone.utc)
    return local_now(db.get_user(conn, user_id), now_utc).date().isoformat()


def due_notices(conn: sqlite3.Connection, now_utc: datetime) -> list[Notice]:
    """Post (and return) every notice that is due now and not posted yet."""
    out = []
    for user in conn.execute("SELECT * FROM users ORDER BY user_id"):
        local = local_now(user, now_utc)
        for kind, (column, _) in KINDS.items():
            hh, mm = map(int, user[column].split(":"))
            at = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if not at <= local < at + LATE_WINDOW:
                continue
            with conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO scheduled_notices (user_id, kind, local_date) "
                    "VALUES (?, ?, ?)", (user["user_id"], kind, local.date().isoformat()))
            if cur.rowcount:
                out.append(Notice(user["user_id"], user["name"], kind, local.date().isoformat()))
    return out


def take_waiting(conn: sqlite3.Connection, user_id: int, local_date: str) -> list[str]:
    """The kinds posted for this user today and not yet shown; marks them shown."""
    rows = conn.execute("SELECT notice_id, kind FROM scheduled_notices WHERE user_id = ? AND "
                        "local_date = ? AND shown_at IS NULL ORDER BY notice_id",
                        (user_id, local_date)).fetchall()
    with conn:
        for r in rows:
            conn.execute("UPDATE scheduled_notices SET shown_at = datetime('now') "
                         "WHERE notice_id = ?", (r["notice_id"],))
    return [r["kind"] for r in rows]


def schedule_text(user: sqlite3.Row) -> str:
    return (f"Your schedule: morning briefing at {user['briefing_time']}, evening review at "
            f"{user['review_time']}, time zone {user['timezone']}. Change it with "
            "'schedule briefing 07:00', 'schedule review 21:30' or 'timezone Europe/London'.")
