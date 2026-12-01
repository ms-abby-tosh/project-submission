"""Fill the database with SYNTHETIC demo users (course rule: no real data).

Run with:  python -m app.seed
Tasks are dated relative to today, so the demo always works.
"""

from datetime import date, timedelta

from app import db
from app.cli import DB_PATH


def write_calendars(today: date, folder=None) -> dict[str, str]:
    """Synthetic test calendars (1.1: 'a calendar data source (synthetic test
    calendars)'), as real .ics files dated relative to today. Returns
    {user name: file name}."""
    from datetime import datetime
    from icalendar import Calendar, Event
    from app.calendar_data import CALENDAR_DIR
    folder = folder or CALENDAR_DIR
    folder.mkdir(parents=True, exist_ok=True)

    def at(d: date, hh: int, mm: int = 0) -> datetime:
        return datetime(d.year, d.month, d.day, hh, mm)

    tomorrow, after = today + timedelta(days=1), today + timedelta(days=2)
    monday = today - timedelta(days=today.weekday())
    thursday = monday + timedelta(days=3)
    saturday = monday + timedelta(days=5)
    plans = {
        "Sarah": [("Team stand-up", at(monday, 9), at(monday, 9, 30),
                   {"FREQ": "WEEKLY", "BYDAY": ["MO", "TU", "WE", "TH", "FR"]}),
                  # The interview is the day after tomorrow, so "Interview prep"
                  # (deadline tomorrow) is the day before it.
                  ("Interview at Acme (incl. travel)", at(after, 10), at(after, 11, 30),
                   None)],
        "Alex": [("Dentist", at(tomorrow, 15), at(tomorrow, 16), None),
                 ("Parkrun", at(saturday, 9), at(saturday, 10), {"FREQ": "WEEKLY"})],
        "Michael": [("Football practice", at(thursday, 18), at(thursday, 20),
                     {"FREQ": "WEEKLY"}),
                    ("Family visit", after, after + timedelta(days=1), None)],   # all day
    }
    files = {}
    for name, events in plans.items():
        cal = Calendar()
        cal.add("prodid", "-//Goal Assistant synthetic test calendar//EN")
        cal.add("version", "2.0")
        for i, (title, start, end, rule) in enumerate(events):
            e = Event()
            e.add("uid", f"{name.lower()}-{i}@synthetic.test")
            e.add("summary", title)
            e.add("dtstart", start)
            e.add("dtend", end)
            if rule:
                e.add("rrule", rule)
            cal.add_component(e)
        files[name] = f"{name.lower()}.ics"
        (folder / files[name]).write_bytes(cal.to_ical())
    return files


def seed(conn, today: date, calendars: bool = False) -> None:
    if db.list_users(conn):
        print("Database already has users; nothing to do.")
        return

    t = today.isoformat()
    yesterday = (today - timedelta(days=1)).isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()

    def past(user_id, title, actuals, estimate=None):
        """Synthetic history: the same task done on earlier weeks."""
        for weeks_ago, minutes in enumerate(actuals, start=1):
            day = (today - timedelta(weeks=weeks_ago)).isoformat()
            tid = db.add_task(conn, user_id, title, day, estimate)
            db.complete_task(conn, user_id, tid, minutes)
            # Date the synthetic history on its own day (it really is in the past:
            # 'undo' and "most recent" must not treat it as a change made today).
            conn.execute("UPDATE tasks SET completed_at = ? || ' 18:00:00', "
                         "created_at = ? || ' 08:00:00' WHERE task_id = ?", (day, day, tid))
            conn.execute("UPDATE task_events SET created_at = ? || ' 18:00:00' "
                         "WHERE task_id = ?", (day, tid))
            conn.commit()

    # Alex: a light, comfortable day
    alex = db.add_user(conn, "Alex")
    run = db.add_goal(conn, alex, "Run a 10K", "Race in March")
    db.add_task(conn, alex, "Morning run", t, 30, goal_id=run)
    db.add_task(conn, alex, "Stretching", t, 15, goal_id=run)
    db.add_task(conn, alex, "Plan weekly meals", t, priority="low")  # no estimate -> guess
    past(alex, "Morning run", [35, 32, 38], 30)                # close to estimate
    db.set_weekly_target(conn, alex, run, "times", 4)          # 1.1: "four times a week"

    # Sarah: an overloaded day, with a task carried forward from yesterday
    sarah = db.add_user(conn, "Sarah")
    job = db.add_goal(conn, sarah, "Get a new job")
    letter = db.add_task(conn, sarah, "Write cover letter", yesterday, 45, goal_id=job)
    db.defer_task(conn, sarah, letter, t, reason="time")
    db.add_task(conn, sarah, "Update CV", t, 60, goal_id=job)
    db.add_task(conn, sarah, "Interview prep", t, 120, goal_id=job,
                priority="high", deadline=tomorrow)            # interview is tomorrow
    db.add_task(conn, sarah, "Call recruiter", t, 30, goal_id=job)
    # The 3.1 story: writing takes Sarah ~75 min, though she plans 30-45.
    past(sarah, "Write cover letter", [70, 80, 75], 30)
    db.set_weekly_target(conn, sarah, job, "times", 5)
    # 2.1 goal hierarchy: goal > objective > milestone > tasks
    apps = db.add_objective(conn, sarah, job, "Strong application materials")
    cv_ready = db.add_milestone(conn, sarah, apps, "CV and cover letter ready", tomorrow)
    ready = db.add_objective(conn, sarah, job, "Interview ready")
    prep = db.add_milestone(conn, sarah, ready, "First interview done", tomorrow)
    for title, mid in (("Write cover letter", cv_ready), ("Update CV", cv_ready),
                       ("Interview prep", prep), ("Call recruiter", prep)):
        conn.execute("UPDATE tasks SET milestone_id = ? WHERE user_id = ? AND title = ? "
                     "AND status != 'completed'", (mid, sarah, title))
    conn.commit()

    # Michael: less free time, and one task left open from yesterday
    michael = db.add_user(conn, "Michael")
    db.set_daily_capacity(conn, michael, 120)
    spanish = db.add_goal(conn, michael, "Learn Spanish")
    db.add_task(conn, michael, "Spanish lesson", t, 20, goal_id=spanish)
    db.add_task(conn, michael, "Return library books", yesterday, 15)
    db.add_task(conn, michael, "Water the plants", t)          # no estimate...
    past(michael, "Water the plants", [10, 15, 10])            # ...but history: ~10 min
    db.set_weekly_target(conn, michael, spanish, "minutes", 60)
    if today.weekday() > 0:     # a lesson earlier this week (not on a Monday demo)
        lesson = db.add_task(conn, michael, "Spanish lesson", yesterday, 20, goal_id=spanish)
        db.complete_task(conn, michael, lesson, 25)

    if calendars:                     # M8: the demo has calendars; most tests don't
        from app.calendar_data import import_calendar
        for name, file in write_calendars(today).items():
            uid = db.get_user_by_name(conn, name)["user_id"]
            import_calendar(conn, uid, file, today.isoformat())

    print("Created synthetic users: Alex, Sarah, Michael"
          + (", with synthetic calendars." if calendars else "."))


if __name__ == "__main__":
    connection = db.connect(str(DB_PATH))
    seed(connection, date.today(), calendars=True)
    connection.close()
