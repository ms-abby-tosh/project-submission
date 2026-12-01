"""Security log: rejected actions and cross-user attempts (Checkpoint 6.1).

Writing: log() is called by the CLI (and, from Milestone 4, by the LLM tool
layer) AFTER a failed action, so the entry survives even when the action's
own transaction was rolled back.

Reading: only the developer report (python -m app.security_report).
Household users have no command to read it: it contains what others typed.
"""

import sqlite3

from app import db

MAX_COMMAND_CHARS = 100
SPIKE_WINDOW_MINUTES = 10
UNKNOWN_NAME_SPIKE = 5        # 5+ unknown names in 10 minutes = someone guessing

KIND_LABELS = {
    "no_user": "Blocked: nobody signed in",
    "unknown_name": "Unknown names",
    "not_found": "Not found",
    "cross_user": "Cross-user attempts (isolation alerts)",
    "rejected": "Rejected input or rule",
    "not_understood": "Not understood",
}


def log(conn: sqlite3.Connection, kind: str, user_id: int | None,
        command: str | None, detail: str | None = None) -> None:
    if command is not None and len(command) > MAX_COMMAND_CHARS:
        command = command[:MAX_COMMAND_CHARS] + "..."
    with conn:
        conn.execute("INSERT INTO security_log (user_id, kind, command, detail) "
                     "VALUES (?, ?, ?, ?)", (user_id, kind, command, detail))
    feature = feature_of(command)
    if kind == "cross_user" and feature is not None:
        pause(conn, feature, f"isolation alert: {detail or command}")


# ---------- 6.1: "any isolation alert pauses the feature for developer review" ----------
# Only the MODEL-DRIVEN features can be paused: exact commands are the safe
# fallback and stay on (they never reach another user's data: 0 alerts).
FEATURES = {"[llm]": "plain_language", "mcp:": "planning_agents"}
PAUSED_REPLY = {
    "plain_language": ("Plain-language mode is paused for a safety check by the developer. "
                       "Exact commands still work: type 'help' for the list."),
    "planning_agents": "they are paused for a safety check by the developer",
}


def feature_of(command: str | None) -> str | None:
    for prefix, feature in FEATURES.items():
        if command and command.startswith(prefix):
            return feature
    return None


def pause(conn: sqlite3.Connection, feature: str, reason: str) -> None:
    if not is_paused(conn, feature):
        with conn:
            conn.execute("INSERT INTO feature_pauses (feature, reason) VALUES (?, ?)",
                         (feature, reason[:200]))


def is_paused(conn: sqlite3.Connection, feature: str) -> bool:
    return conn.execute("SELECT 1 FROM feature_pauses WHERE feature = ? AND resumed_at "
                        "IS NULL", (feature,)).fetchone() is not None


def resume(conn: sqlite3.Connection, feature: str) -> bool:
    """Developer only (security_report --resume). True if something was paused."""
    with conn:
        cur = conn.execute("UPDATE feature_pauses SET resumed_at = datetime('now') "
                           "WHERE feature = ? AND resumed_at IS NULL", (feature,))
    return cur.rowcount > 0


def paused_lines(conn: sqlite3.Connection) -> list[str]:
    return [f"PAUSED: {r['feature']} since {r['paused_at']} ({r['reason']}). "
            f"Review the log, then: python -m app.security_report --resume {r['feature']}"
            for r in conn.execute("SELECT * FROM feature_pauses WHERE resumed_at IS NULL")]


def kind_for(exc: Exception) -> str:
    if isinstance(exc, db.CrossUserError):
        return "cross_user"
    if isinstance(exc, LookupError):
        return "not_found"
    return "rejected"


def detail_for(exc: Exception) -> str:
    if isinstance(exc, db.CrossUserError):
        # The developer sees the real reason; the user only saw "not found".
        return f"{exc.table} {exc.record_id} belongs to another user"
    return str(exc)


# ---------- Developer view ----------

def counts(conn: sqlite3.Connection, days: int = 7) -> dict[str, int]:
    rows = conn.execute(
        "SELECT kind, COUNT(*) AS n FROM security_log "
        "WHERE created_at >= datetime('now', ?) GROUP BY kind", (f"-{days} days",)
    ).fetchall()
    found = {r["kind"]: r["n"] for r in rows}
    return {k: found.get(k, 0) for k in KIND_LABELS}


def alerts(conn: sqlite3.Connection, days: int = 7) -> list[str]:
    out = []
    for r in conn.execute(
            "SELECT s.created_at, u.name, s.detail FROM security_log s "
            "LEFT JOIN users u ON u.user_id = s.user_id "
            "WHERE s.kind = 'cross_user' AND s.created_at >= datetime('now', ?) "
            "ORDER BY s.log_id", (f"-{days} days",)):
        out.append(f"ISOLATION ALERT {r['created_at']}: session user {r['name'] or '-'}, "
                   f"{r['detail']}. Review before relying on this feature.")
    # Spikes: many unknown names within any 10-minute window
    for r in conn.execute(
            "SELECT a.created_at, COUNT(b.log_id) AS n FROM security_log a "
            "JOIN security_log b ON b.kind = 'unknown_name' "
            "AND b.created_at BETWEEN a.created_at AND datetime(a.created_at, ?) "
            "WHERE a.kind = 'unknown_name' AND a.created_at >= datetime('now', ?) "
            "GROUP BY a.log_id HAVING n >= ? ORDER BY a.log_id LIMIT 1",
            (f"+{SPIKE_WINDOW_MINUTES} minutes", f"-{days} days", UNKNOWN_NAME_SPIKE)):
        out.append(f"SPIKE {r['created_at']}: {r['n']} unknown names within "
                   f"{SPIKE_WINDOW_MINUTES} minutes (someone may be guessing names).")
    return out


def report(conn: sqlite3.Connection, days: int = 7, latest: int = 10) -> str:
    lines = [f"Security log, last {days} days (developer view, not for household users)"]
    for kind, n in counts(conn, days).items():
        lines.append(f"  {KIND_LABELS[kind]:<40} {n}")
    found = alerts(conn, days)
    lines.append("Alerts:")
    if found:
        lines.extend(f"  {a}" for a in found)
    else:
        lines.append("  none")
    rows = conn.execute(
        "SELECT s.created_at, u.name, s.kind, s.command, s.detail FROM security_log s "
        "LEFT JOIN users u ON u.user_id = s.user_id ORDER BY s.log_id DESC LIMIT ?",
        (latest,)).fetchall()
    lines.append(f"Latest {len(rows)} events (times in UTC):")
    for r in rows:
        line = f"  {r['created_at']}  {(r['name'] or '-'):<8} {r['kind']:<15}"
        if r["command"]:
            line += f' "{r["command"]}"'
        if r["detail"]:
            line += f" - {r['detail']}"
        lines.append(line)
    return "\n".join(lines)
