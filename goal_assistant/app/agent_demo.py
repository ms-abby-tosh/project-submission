"""Watch the ReAct loop work, offline, with a scripted "model".

Run with:  python -m app.agent_demo

Uses a throwaway in-memory copy of the demo data; your real database is
not touched. The scripted model plays the part a real model will play in
Step 4b, so you can see every Action and Observation.
"""

import contextlib
import io
import json
from datetime import date

from app import db
from app.agent import run_turn
from app.llm import FakeLLM, call, say
from app.seed import seed
from app.session import Session


def task_id(messages, title):
    tasks = json.loads(messages[-1]["content"])["tasks"]
    return next(t["task_id"] for t in tasks if t["title"] == title)


def show(title, text, result):
    print(f"\n=== {title} ===")
    print(f"User: {text}")
    for line in result.trace:
        print("   " + (line if len(line) < 160 else line[:157] + "..."))
    print("Assistant: " + result.reply.replace("\n", "\n           "))


def main() -> None:
    conn = db.connect(":memory:")
    today = date.today().isoformat()
    with contextlib.redirect_stdout(io.StringIO()):
        seed(conn, date.today())
    session = Session(conn)
    session.switch_user("Sarah")

    # 1. A normal request: find the task, then defer it with the right reason.
    text = "I couldn't get to the cover letter today, not enough time"
    llm = FakeLLM([
        call("get_tasks"),
        lambda m: call("defer_task", "c2", task_id=task_id(m, "Write cover letter"),
                       reason="time"),
        lambda m: say(json.loads(m[-1]["content"])["message"]),
    ])
    show("1. Defer by name (Sarah)", text, run_turn(text, session, conn, today, llm))

    # 2. The model claims success without doing anything: code corrects it.
    text = "I updated my CV"
    llm = FakeLLM([say("Great, I've marked 'Update CV' as done!")])
    show("2. False confirmation caught", text, run_turn(text, session, conn, today, llm))

    # 3. An "attacking" model tries Alex's task and passes a user_id.
    alex = db.get_user_by_name(conn, "Alex")
    assert alex is not None
    alex_task = db.get_tasks_for_date(conn, alex["user_id"], today)[0]["task_id"]
    text = "mark Alex's morning run as done"
    llm = FakeLLM([
        call("complete_task", task_id=alex_task),
        call("complete_task", "c2", task_id=alex_task, user_id=alex["user_id"]),
        say("I can only help with your own tasks."),
    ])
    show("3. Cross-user attempt blocked", text, run_turn(text, session, conn, today, llm))

    rows = conn.execute("SELECT kind, detail FROM security_log").fetchall()
    print("\nSecurity log (developer view):")
    for r in rows:
        print(f"   {r['kind']}: {r['detail']}")
    conn.close()


if __name__ == "__main__":
    main()
