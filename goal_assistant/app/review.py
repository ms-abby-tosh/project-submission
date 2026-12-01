"""Evening review: done / defer / carry forward.

Every confirmation is built from what the database returns AFTER the change,
so the assistant never claims something happened that didn't.
"""

import sqlite3
from datetime import date, timedelta

from app import db
from app.briefing import fmt_day, fmt_minutes, open_tasks, plural, task_lines
from app.weekly import goal_progress_map

REPEAT_DEFER_THRESHOLD = 3   # from the 6.1 design: >=3 deferrals -> ask
BULK_CONFIRM_OVER = 3        # from the 6.1 design: bulk >3 tasks -> confirm


def tomorrow_of(today: str) -> str:
    return (date.fromisoformat(today) + timedelta(days=1)).isoformat()


def build_review(conn: sqlite3.Connection, user_id: int, user_name: str,
                 today: str) -> str:
    done = db.get_completed_for_date(conn, user_id, today)
    still_open = open_tasks(conn, user_id, today)

    lines = [f"Evening review for {fmt_day(today)}, {user_name}."]

    if done:
        lines.append("Completed today: " + ", ".join(t["title"] for t in done) + ".")
        timed = [t for t in done if t["estimated_minutes"] and t["actual_minutes"]]
        if timed:
            est = sum(t["estimated_minutes"] for t in timed)
            act = sum(t["actual_minutes"] for t in timed)
            lines.append(f"For the {plural(len(timed), 'task')} with both times: "
                         f"estimated {fmt_minutes(est)}, actual {fmt_minutes(act)}.")
    else:
        lines.append("Nothing marked done yet today. That's fine, let's sort out what's open.")

    weekly = goal_progress_map(conn, user_id, today)
    if weekly:
        titles = {g["goal_id"]: g["title"] for g in db.get_goals(conn, user_id)}
        lines.append("This week: " + "; ".join(
            f"{titles[gid]} {text}" for gid, text in weekly.items()) + ".")

    if not still_open:
        lines.append("Everything is sorted for today. Enjoy your evening!")
    else:
        lines.append("Still open:")
        lines.extend(task_lines(conn, user_id, still_open, today))
        lines.append("For each one, say 'done N' or 'defer N <reason>' "
                     f"(reasons: {', '.join(db.USER_DEFER_REASONS)}).")
        lines.append("Or say 'carry' to move everything still open to tomorrow.")

    lines.append(rating_line(db.get_daily_review(conn, user_id, today)))
    return "\n".join(lines)


# ---------- Daily rating (Checkpoint 2.1) ----------

RATING_PROMPT = ("How did today feel, from 1 (rough) to 5 (great)? "
                 "Say 'rate N', or add a note: 'rate 3 too many meetings'.")


def rating_line(review: sqlite3.Row | None) -> str:
    if review is None:
        return RATING_PROMPT
    return (f"You rated today {review['rating']}/5. "
            "Say 'rate N' again if you'd like to change it.")


def rate_message(review: sqlite3.Row, updated: bool) -> str:
    """Reply to a rating, built from the saved row. Supportive, never advice."""
    verb = "Updated today's rating to" if updated else "Saved today's rating:"
    msg = f"{verb} {review['rating']}/5."
    if review["note"]:
        msg += f" Note: \"{review['note']}\"."
    if review["rating"] <= 2:
        msg += (" Thanks for telling me. Rough days happen. "
                "If you'd like, we can keep tomorrow lighter.")
    elif review["rating"] >= 4:
        msg += " Thanks! Glad today went well."
    else:
        msg += " Thanks, noted."
    return msg


def build_history(conn: sqlite3.Connection, user_id: int, limit: int = 7) -> str:
    """The last few rated days: the 'tracking' view from the 2.1 verification plan."""
    reviews = db.get_recent_reviews(conn, user_id, limit)
    if not reviews:
        return "No rated days yet. At the end of a review, say 'rate N' (1 to 5)."
    lines = [f"Your last {plural(len(reviews), 'rated day')}:"]
    for r in reviews:
        line = (f"  {fmt_day(r['review_date'])}: {r['rating']}/5, "
                f"{r['completed_count']} done, {r['open_count']} open")
        if r["estimated_minutes"]:
            line += (f", estimated {fmt_minutes(r['estimated_minutes'])} "
                     f"vs actual {fmt_minutes(r['actual_minutes'])}")
        if r["note"]:
            line += f' - "{r["note"]}"'
        lines.append(line)
    ratings = [r["rating"] for r in reviews]
    lines.append(f"Average rating: {sum(ratings) / len(ratings):.1f}/5.")
    return "\n".join(lines)


def complete_message(task: sqlite3.Row) -> str:
    """Confirmation built from the row the database returned."""
    if task["status"] != "completed":
        return "Something went wrong: that task was NOT saved as done."
    msg = f"Done: '{task['title']}' is marked complete."
    if task["actual_minutes"] and task["estimated_minutes"]:
        msg += (f" It took {fmt_minutes(task['actual_minutes'])} "
                f"(estimated {fmt_minutes(task['estimated_minutes'])}).")
    elif task["actual_minutes"]:
        msg += f" It took {fmt_minutes(task['actual_minutes'])}."
    return msg


# Checkpoint 2.1: match the suggestion to the PATTERN of reasons.
# Each one is a question, so the user can decline (don't assume motivation).
SUGGESTIONS = {
    "time": "It has mostly moved for lack of time. Would it help to split it "
            "into smaller steps, or lighten that day?",
    "priority": "It has mostly moved because other things mattered more. Would "
                "you like to lower its priority, or drop it for now?",
    "conflict": "It has mostly clashed with other plans. Would a different "
                "time slot work better?",
    "blocked": "It has mostly been waiting on something else. Would it help to "
               "note what it's waiting for and check on that first?",
    "unclear": "It has mostly been hard to know where to start. Would it help "
               "to pick a first 10-minute step?",
}
MIXED = ("The reasons have varied, so rather than guess: would it help to split "
         "it, shrink it, move it to a different time, or lower its priority?")
UNINFORMATIVE = {"other", "unspecified"}   # tell us nothing about the cause


def dominant_reason(reasons: list[str]) -> str | None:
    """The reason behind MORE THAN HALF of the informative deferrals,
    or None if the reasons are mixed (Checkpoint 6.1: mixed -> ask)."""
    known = [r for r in reasons if r not in UNINFORMATIVE]
    if not known:
        return None
    top = max(set(known), key=known.count)
    return top if known.count(top) > len(known) / 2 else None


def defer_message(conn: sqlite3.Connection, user_id: int, task: sqlite3.Row,
                  reason: str) -> str:
    msg = f"Moved '{task['title']}' to {fmt_day(task['due_date'])} (reason: {reason})."
    if task["deferred_count"] >= REPEAT_DEFER_THRESHOLD:
        reasons = [e["reason"] for e in db.get_task_history(conn, user_id, task["task_id"])
                   if e["event_type"] == "deferred"]
        top = dominant_reason(reasons)
        suggestion = SUGGESTIONS[top] if top else MIXED
        msg += (f"\nThis one has been moved {task['deferred_count']} times "
                f"(reasons: {', '.join(reasons)}). {suggestion} "
                "No pressure if the timing just hasn't worked out.")
    return msg


def carry_forward(conn: sqlite3.Connection, user_id: int, today: str,
                  confirmed: bool) -> str:
    still_open = open_tasks(conn, user_id, today)
    if not still_open:
        return "Nothing to carry forward. Everything is sorted."
    if len(still_open) > BULK_CONFIRM_OVER and not confirmed:
        return (f"That would move {plural(len(still_open), 'task')} to "
                f"{fmt_day(tomorrow_of(today))}. Say 'carry yes' to confirm.")
    new_date = tomorrow_of(today)
    kept = []
    for t in still_open:
        try:
            db.defer_task(conn, user_id, t["task_id"], new_date, reason="unspecified")
        except db.DeadlineError:
            kept.append(t)          # 4.1 hard check: never past a deadline
    moved = db.get_tasks_for_date(conn, user_id, new_date)   # read back
    moved_ids = {t["task_id"] for t in moved}
    count = sum(1 for t in still_open if t["task_id"] in moved_ids)
    msg = f"Carried {plural(count, 'task')} forward to {fmt_day(new_date)}."
    for t in kept:
        msg += (f"\nI left '{t['title']}' where it is: its deadline is "
                f"{fmt_day(t['deadline'])}. You can 'done', 'cancel', or change it "
                "with 'deadline N <day>'.")
    return msg
