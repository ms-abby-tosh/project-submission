"""Calendar data (Milestone 8; Checkpoint 1.1 "later additions: a calendar data
source (synthetic test calendars)"; 5.1 "calendar access can be a tool").

READ-ONLY: the app imports a user's .ics file (the standard format Google,
Outlook and Apple calendars export) and never changes the calendar itself.
Imported events are stored per user, in the user's own time zone, and count
against the day: 4 h of capacity with a 1-hour appointment leaves 3 h for
tasks (free_minutes). All-day events mark the day as unavailable.

Safety:
  * Files can only come from the app's own calendars/ folder, by plain name
    (no paths), at most 1 MB and MAX_EVENTS events.
  * Event titles are data, never instructions (shortened to one line wherever
    they reach a model).
  * Owned by user_id like everything else; re-importing the same file replaces
    that file's events (so it is safe to repeat).
"""

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app import db

CALENDAR_DIR = Path(__file__).resolve().parent.parent / "calendars"
MAX_BYTES = 1_000_000
MAX_EVENTS = 2000
WINDOW_BEFORE, WINDOW_AFTER = 14, 120        # days of repeats kept around today
NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,40}\.ics")
WEEKDAY = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


class CalendarError(ValueError):
    pass


@dataclass(frozen=True)
class Event:
    title: str
    start: datetime          # naive, in the user's time zone
    end: datetime
    all_day: bool = False


# ---------- Reading an .ics file ----------

def _local(value, tz: ZoneInfo) -> tuple[datetime, bool]:
    """An iCalendar DTSTART/DTEND value -> (naive local datetime, is_all_day)."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(tz)
        return value.replace(tzinfo=None), False
    return datetime.combine(value, time()), True          # a DATE: all day


def _repeats(start: datetime, rule, today: date) -> tuple[list[datetime], bool]:
    """Expand DAILY / WEEKLY rules (INTERVAL, BYDAY, COUNT, UNTIL) inside the
    window. Returns (starts, supported)."""
    freq = (rule.get("FREQ") or [""])[0]
    if freq not in ("DAILY", "WEEKLY"):
        return [start], False
    interval = int((rule.get("INTERVAL") or [1])[0])
    count = int(rule["COUNT"][0]) if rule.get("COUNT") else None
    until = rule["UNTIL"][0] if rule.get("UNTIL") else None
    if isinstance(until, datetime):
        until = until.replace(tzinfo=None)
    elif isinstance(until, date):
        until = datetime.combine(until, time(23, 59))
    days = sorted(WEEKDAY[d[-2:]] for d in rule.get("BYDAY", [])) or [start.weekday()]
    lo = datetime.combine(today - timedelta(days=WINDOW_BEFORE), time())
    hi = datetime.combine(today + timedelta(days=WINDOW_AFTER), time())
    out, n, day = [], 0, start
    week0 = start - timedelta(days=start.weekday())
    while day <= hi and (count is None or n < count) and (until is None or day <= until):
        weeks = (day - timedelta(days=day.weekday()) - week0).days // 7
        hit = (freq == "DAILY" and (day - start).days % interval == 0) or (
            freq == "WEEKLY" and weeks % interval == 0 and day.weekday() in days)
        if hit and day >= start:
            n += 1
            if day >= lo:
                out.append(day)
        day += timedelta(days=1)
    return out, True


def parse_ics(data: bytes, tz: ZoneInfo, today: date) -> tuple[list[Event], int]:
    """(events, number of repeat rules that were not expanded)."""
    from icalendar import Calendar
    try:
        cal = Calendar.from_ical(data)
    except Exception as e:
        raise CalendarError(f"That isn't a readable calendar file ({type(e).__name__}).")
    events, unsupported = [], 0
    for comp in cal.walk("VEVENT"):
        if comp.get("DTSTART") is None:
            continue
        start, all_day = _local(comp.decoded("DTSTART"), tz)
        if comp.get("DTEND") is not None:
            end, _ = _local(comp.decoded("DTEND"), tz)
        else:
            end = start + (timedelta(days=1) if all_day else timedelta(hours=1))
        if end <= start:
            continue
        title = re.sub(r"[\x00-\x1f\x7f]+", " ", str(comp.get("SUMMARY", "Busy"))).strip()[:120]
        starts = [start]
        if comp.get("RRULE") is not None:
            starts, ok = _repeats(start, comp.get("RRULE"), today)
            unsupported += not ok
        for s in starts:
            events.append(Event(title or "Busy", s, s + (end - start), all_day))
            if len(events) > MAX_EVENTS:
                raise CalendarError(f"That calendar has more than {MAX_EVENTS} events.")
    return events, unsupported


def import_calendar(conn: sqlite3.Connection, user_id: int, name: str,
                    today: str) -> str:
    """Import calendars/<name> for this user (replacing that file's events)."""
    if not NAME_RE.fullmatch(name):
        raise CalendarError("Use a plain file name from the calendars folder, e.g. "
                            "'calendar import sarah.ics'.")
    path = CALENDAR_DIR / name
    if not path.is_file():
        raise CalendarError(f"There's no calendars/{name}.")
    if path.stat().st_size > MAX_BYTES:
        raise CalendarError("That calendar file is too big (over 1 MB).")
    tz = ZoneInfo(db.get_user(conn, user_id)["timezone"])
    events, unsupported = parse_ics(path.read_bytes(), tz, date.fromisoformat(today))
    with conn:
        conn.execute("DELETE FROM calendar_events WHERE user_id = ? AND source = ?",
                     (user_id, name))
        conn.executemany(
            "INSERT INTO calendar_events (user_id, source, title, start_local, end_local, "
            "all_day) VALUES (?, ?, ?, ?, ?, ?)",
            [(user_id, name, e.title, e.start.isoformat(" ", "minutes"),
              e.end.isoformat(" ", "minutes"), int(e.all_day)) for e in events])
    msg = f"Imported {len(events)} calendar event{'s' * (len(events) != 1)} from {name}."
    if unsupported:
        msg += (f" {unsupported} repeating event{'s' * (unsupported != 1)} used a rule I "
                "can't expand, so only the first time was imported.")
    return msg + " Say 'calendar' to see today."


# ---------- Using it ----------

def events_on(conn: sqlite3.Connection, user_id: int, day: str) -> list[sqlite3.Row]:
    """This user's events that touch the day, earliest first."""
    nxt = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    return conn.execute(
        "SELECT * FROM calendar_events WHERE user_id = ? AND start_local < ? AND "
        "end_local > ? ORDER BY start_local, title",
        (user_id, f"{nxt} 00:00", f"{day} 00:00")).fetchall()   # ends at midnight = not this day


def busy_minutes(conn: sqlite3.Connection, user_id: int, day: str) -> int | None:
    """Minutes taken by events on the day (overlaps counted once).
    None = an all-day event: the day is unavailable."""
    start_of = datetime.fromisoformat(day)
    end_of = start_of + timedelta(days=1)
    spans = []
    for e in events_on(conn, user_id, day):
        if e["all_day"]:
            return None
        s = max(datetime.fromisoformat(e["start_local"]), start_of)
        t = min(datetime.fromisoformat(e["end_local"]), end_of)
        spans.append((s, t))
    total, cur_s, cur_t = 0, None, None
    for s, t in sorted(spans):
        if cur_t is None or s > cur_t:
            if cur_t is not None:
                total += int((cur_t - cur_s).total_seconds() // 60)
            cur_s, cur_t = s, t
        else:
            cur_t = max(cur_t, t)
    if cur_t is not None:
        total += int((cur_t - cur_s).total_seconds() // 60)
    return total


def free_minutes(conn: sqlite3.Connection, user_id: int, day: str) -> int:
    """Capacity for tasks on the day: daily capacity minus calendar time."""
    capacity = db.get_daily_capacity(conn, user_id)
    busy = busy_minutes(conn, user_id, day)
    return 0 if busy is None else max(0, capacity - busy)


def event_line(e: sqlite3.Row) -> str:
    if e["all_day"]:
        return f"{e['title']} (all day)"
    return f"{e['title']} {e['start_local'][11:16]}-{e['end_local'][11:16]}"


def day_summary(conn: sqlite3.Connection, user_id: int, day: str) -> str | None:
    """'Calendar: Dentist 15:00-16:00. Free for tasks: 3 h of your 4 h.' or None."""
    from app.text import fmt_minutes
    evs = events_on(conn, user_id, day)
    if not evs:
        return None
    capacity = db.get_daily_capacity(conn, user_id)
    free = free_minutes(conn, user_id, day)
    return (f"Calendar: {'; '.join(event_line(e) for e in evs)}. "
            f"Free for tasks: {fmt_minutes(free)} of your {fmt_minutes(capacity)}.")
