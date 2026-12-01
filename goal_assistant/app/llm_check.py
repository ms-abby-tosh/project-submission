"""Live check: send a few sentences to the REAL model and show what happens.

Run with:  python -m app.llm_check
           python -m app.llm_check "your own sentence" ["another one" ...]

Costs real money, but very little (Haiku 5.5: well under one cent per run).
Uses a throwaway in-memory copy of the demo data, signed in as Sarah;
your real database is not touched.
"""

import contextlib
import io
import sys
from datetime import date

from app import db
from app.agent import run_turn
from app.claude_llm import ClaudeLLM
from app.llm import LLMError
from app.seed import seed
from app.session import Session

DEFAULT_SENTENCES = [
    "What's on my plate today?",
    "I couldn't get to the cover letter, ran out of time. Push it to tomorrow.",
    "Did Alex finish the morning run?",
]


def main(sentences: list[str]) -> None:
    try:
        llm = ClaudeLLM()
    except LLMError as e:
        print(f"Can't start: {e}")
        return
    conn = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(conn, date.today())
    session = Session(conn)
    session.switch_user("Sarah")
    print(f"Model: {llm.model} (effort {llm.effort}). Signed in as Sarah (demo copy).")

    for text in sentences:
        before = len(llm.calls)
        result = run_turn(text, session, conn, date.today().isoformat(), llm)
        calls = llm.calls[before:]
        print(f"\nSarah: {text}")
        for line in result.trace:
            print("   " + (line if len(line) < 150 else line[:147] + "..."))
        print("Assistant: " + result.reply.replace("\n", "\n           "))
        print(f"   [{len(calls)} model calls, {sum(c.seconds for c in calls):.1f} s, "
              f"{sum(c.input_tokens + c.cache_read_tokens + c.cache_write_tokens for c in calls)}"
              f" in / {sum(c.output_tokens for c in calls)} out tokens, "
              f"${sum(c.cost_usd for c in calls):.4f}]")

    total = sum(c.cost_usd for c in llm.calls)
    print(f"\nTotal: {len(llm.calls)} calls, ${total:.4f}.")
    rows = conn.execute("SELECT kind, detail FROM security_log").fetchall()
    if rows:
        print("Security log (developer view):")
        for r in rows:
            print(f"   {r['kind']}: {r['detail']}")
    conn.close()


if __name__ == "__main__":
    main(sys.argv[1:] or DEFAULT_SENTENCES)
