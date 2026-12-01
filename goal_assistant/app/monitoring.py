"""Developer view of plain-language turns (6.1 runtime monitoring).

6.1: "logs of calls, latency, fallbacks ... with alerts on spikes", and the
targets "simple turns <=5 s" and "fallback rate <10%". Reads llm_log, which
holds numbers only (never what anyone typed). Shown by
python -m app.security_report, not inside the app.
"""

import sqlite3

TURN_SECONDS_TARGET = 5.0      # 6.1: simple turns <= 5 s
FALLBACK_RATE_TARGET = 0.10    # 6.1: fallback rate < 10%
MIN_TURNS_FOR_RATES = 10       # don't raise rate alerts on a handful of turns
FALLBACK_SPIKE = 3             # 3+ fallbacks within 10 minutes = model trouble
SPIKE_WINDOW_MINUTES = 10

OUTCOME_LABELS = {
    "ok": "Answered",
    "held": "Changes held for a yes (bulk rule)",
    "fallback": "Model unreachable: fallback reply",
    "limit": "Stopped at the 6 tool-call limit",
    "tone_fixed": "Judgmental wording, rewritten",
    "tone_fallback": "Judgmental wording, neutral reply used",
    "sensitive_distress": "Sensitive: distress (support message)",
    "sensitive_health": "Sensitive: health (no advice)",
    "sensitive_money": "Sensitive: money (no advice)",
}


def summary(conn: sqlite3.Connection, days: int = 7) -> dict:
    since = (f"-{days} days",)
    rows = conn.execute("SELECT * FROM llm_log WHERE created_at >= datetime('now', ?)",
                        since).fetchall()
    # Latency is judged on turns that really used the model.
    model_turns = [r for r in rows if r["model_calls"] > 0]
    secs = sorted(r["seconds"] for r in model_turns)
    outcomes = {k: 0 for k in OUTCOME_LABELS}
    for r in rows:
        outcomes[r["outcome"]] += 1
    fallback_base = sum(1 for r in rows if not r["outcome"].startswith("sensitive"))
    return {
        "turns": len(rows),
        "outcomes": outcomes,
        "model_calls": sum(r["model_calls"] for r in rows),
        "cost_usd": sum(r["cost_usd"] for r in rows),
        "avg_seconds": sum(secs) / len(secs) if secs else 0.0,
        "p95_seconds": secs[min(len(secs) - 1, int(0.95 * len(secs)))] if secs else 0.0,
        "over_target": sum(1 for s in secs if s > TURN_SECONDS_TARGET),
        "model_turns": len(model_turns),
        "fallback_rate": outcomes["fallback"] / fallback_base if fallback_base else 0.0,
        "fallback_base": fallback_base,
    }


def alerts(conn: sqlite3.Connection, days: int = 7) -> list[str]:
    s = summary(conn, days)
    out = []
    if s["fallback_base"] >= MIN_TURNS_FOR_RATES and s["fallback_rate"] >= FALLBACK_RATE_TARGET:
        out.append(f"FALLBACK RATE {s['fallback_rate']:.0%} (target under "
                   f"{FALLBACK_RATE_TARGET:.0%}): check the API key, credit or network.")
    if (s["model_turns"] >= MIN_TURNS_FOR_RATES
            and s["p95_seconds"] > TURN_SECONDS_TARGET):
        out.append(f"SLOW: 95% of turns take up to {s['p95_seconds']:.1f} s "
                   f"(target {TURN_SECONDS_TARGET:.0f} s).")
    for r in conn.execute(
            "SELECT a.created_at, COUNT(b.log_id) AS n FROM llm_log a "
            "JOIN llm_log b ON b.outcome = 'fallback' "
            "AND b.created_at BETWEEN a.created_at AND datetime(a.created_at, ?) "
            "WHERE a.outcome = 'fallback' AND a.created_at >= datetime('now', ?) "
            "GROUP BY a.log_id HAVING n >= ? ORDER BY a.log_id LIMIT 1",
            (f"+{SPIKE_WINDOW_MINUTES} minutes", f"-{days} days", FALLBACK_SPIKE)):
        out.append(f"SPIKE {r['created_at']}: {r['n']} fallbacks within "
                   f"{SPIKE_WINDOW_MINUTES} minutes (the model may be down).")
    if s["outcomes"]["tone_fallback"]:
        out.append(f"TONE: {s['outcomes']['tone_fallback']} replies stayed judgmental "
                   "after a rewrite; review the prompt or upgrade the filter (6.1).")
    return out


def report(conn: sqlite3.Connection, days: int = 7) -> str:
    s = summary(conn, days)
    lines = [f"Plain-language turns, last {days} days (numbers only, no text kept)",
             f"  Turns {s['turns']}, model calls {s['model_calls']}, "
             f"cost ${s['cost_usd']:.4f}"]
    if s["model_turns"]:
        lines.append(f"  Time per turn: average {s['avg_seconds']:.1f} s, 95% within "
                     f"{s['p95_seconds']:.1f} s; {s['over_target']} of {s['model_turns']} "
                     f"over {TURN_SECONDS_TARGET:.0f} s")
    lines.append(f"  Fallback rate {s['fallback_rate']:.0%} (target under "
                 f"{FALLBACK_RATE_TARGET:.0%})")
    for kind, n in s["outcomes"].items():
        lines.append(f"  {OUTCOME_LABELS[kind]:<40} {n}")
    found = alerts(conn, days)
    lines.append("LLM alerts:")
    lines.extend(f"  {a}" for a in found) if found else lines.append("  none")
    return "\n".join(lines)
