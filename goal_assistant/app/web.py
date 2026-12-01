"""A thin chat page over the same app (the terminal's handle(), unchanged).

    python -m app.web                 # http://127.0.0.1:8000  (model on if a key is set)
    python -m app.web --offline       # no model: exact commands only
    python -m app.web --db /tmp/x.db  # another database file (e.g. for a trial run)

Nothing about the assistant changes here: every message goes to cli.handle(),
so privacy, receipts, the bulk rule, guardrails and undo are the same code the
tests cover. This file only adds:
  * ONE SESSION PER BROWSER: a random, unguessable cookie (HttpOnly,
    SameSite=Strict) picks that browser's Session, so two people's browsers
    never share a "This is Sarah"; the 10-minute timeout still applies.
  * SAFE DISPLAY: replies contain user data (task and calendar titles), so the
    page shows them as TEXT, never as HTML, and a strict Content-Security-Policy
    allows only this page's own script.
  * LOCAL ONLY: it listens on 127.0.0.1 (this computer), like the terminal app.
  * One request at a time (a lock), which suits a household device and SQLite.
"""

import secrets
import sys
import threading
import time
from datetime import datetime, timezone

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from app import db
from app.cli import DB_PATH, _planning_agents, _start_retrieval, _today_for, handle
from app.scheduler import due_notices
from app.session import Session

COOKIE = "ga_session"
MAX_CHARS = 1000                     # one message
MAX_SESSIONS = 50                    # browsers remembered at once (oldest dropped)
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class WebApp:
    def __init__(self, conn, llm=None, planning=None, clock=time.monotonic):
        self.conn, self.llm, self.planning, self.clock = conn, llm, planning, clock
        self.sessions: dict[str, tuple[Session, float]] = {}
        self.notices: list[tuple[int, str]] = []        # (id, text), names only
        self.lock = threading.Lock()

    def session_for(self, sid: str | None) -> tuple[str, Session]:
        if sid and sid in self.sessions:
            s, _ = self.sessions[sid]
        else:
            sid, s = secrets.token_urlsafe(24), Session(self.conn)
            if len(self.sessions) >= MAX_SESSIONS:       # forget the least recent
                oldest = min(self.sessions, key=lambda k: self.sessions[k][1])
                del self.sessions[oldest]
        self.sessions[sid] = (s, self.clock())
        return sid, s

    def message(self, sid: str | None, text: str) -> tuple[str, dict]:
        with self.lock:
            sid, s = self.session_for(sid)
            text = (text or "").strip()
            if not text:
                reply = "Type a message, or 'help' for the commands."
            elif len(text) > MAX_CHARS:
                reply = f"That message is too long (over {MAX_CHARS} characters)."
            else:
                reply = handle(text, s, self.conn, _today_for(self.conn, s, text), self.llm,
                               False, self.planning)
            return sid, {"reply": reply,
                         "user": s.user_name if s._user_id is not None else None}

    def post_notices(self, now_utc: datetime) -> None:
        with self.lock:
            for n in due_notices(self.conn, now_utc):
                self.notices.append((len(self.notices) + 1, n.text))

    def notices_after(self, after: int) -> list[dict]:
        return [{"id": i, "text": t} for i, t in self.notices if i > after]


def build(web: WebApp) -> Starlette:
    def secure(resp: Response) -> Response:
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def page(request: Request):
        return secure(HTMLResponse(PAGE))

    async def script(request: Request):
        return secure(Response(SCRIPT, media_type="text/javascript"))

    async def style(request: Request):
        return secure(Response(STYLE, media_type="text/css"))

    async def api_message(request: Request):
        try:
            body = await request.json()
            text = body.get("text", "") if isinstance(body, dict) else ""
        except Exception:
            text = ""
        if not isinstance(text, str):
            text = ""
        # In a worker thread: the planner starts its own event loop (asyncio.run),
        # which can't happen inside the server's loop (found by the tests: it fell
        # back to the basic plan).
        sid, out = await run_in_threadpool(web.message, request.cookies.get(COOKIE), text)
        resp = secure(JSONResponse(out))
        resp.set_cookie(COOKIE, sid, httponly=True, samesite="strict", path="/")
        return resp

    async def api_notices(request: Request):
        try:
            after = int(request.query_params.get("after", "0"))
        except ValueError:
            after = 0
        return secure(JSONResponse({"notices": web.notices_after(after)}))

    return Starlette(routes=[
        Route("/", page), Route("/app.js", script), Route("/app.css", style),
        Route("/api/message", api_message, methods=["POST"]),
        Route("/api/notices", api_notices),
    ])


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Goal Assistant</title><link rel="stylesheet" href="/app.css"></head>
<body>
<header><h1>Goal Assistant</h1><span id="who">Not signed in: say "This is Sarah"</span></header>
<main id="log" aria-live="polite"></main>
<nav id="quick" aria-label="Quick commands">
  <button data-cmd="briefing">Briefing</button><button data-cmd="tasks">Tasks</button>
  <button data-cmd="calendar">Calendar</button><button data-cmd="goals">Goals</button>
  <button data-cmd="plan tomorrow">Plan tomorrow</button><button data-cmd="accept">Accept</button>
  <button data-cmd="undo">Undo</button><button data-cmd="help">Help</button>
  <button data-cmd="bye">Bye</button>
</nav>
<form id="form"><input id="text" autocomplete="off" maxlength="1000"
  placeholder="Type a command or a sentence, e.g. 'this is sarah'" aria-label="Message">
<button id="send" type="submit">Send</button></form>
<script src="/app.js"></script></body></html>"""

STYLE = """
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, sans-serif; background: #f6f7f9; color: #191919;
       display: flex; flex-direction: column; height: 100vh; }
header { background: #257de0; color: white; padding: 10px 18px; display: flex;
         align-items: baseline; gap: 16px; }
header h1 { font-size: 20px; margin: 0; }
#who { font-size: 14px; opacity: 0.95; }
main { flex: 1; overflow-y: auto; padding: 16px 18px; }
.msg { max-width: 860px; margin: 8px 0; padding: 10px 14px; border-radius: 10px;
       white-space: pre-wrap; font-family: ui-monospace, Menlo, Consolas, monospace;
       font-size: 14px; line-height: 1.45; }
.me { background: #257de0; color: white; margin-left: auto; width: fit-content; }
.bot { background: white; border: 1px solid #dde1e6; }
.note { background: #fff7e0; border: 1px solid #f2d27a; }
.wait { color: #666; font-style: italic; }
nav { padding: 6px 18px; display: flex; flex-wrap: wrap; gap: 6px; }
nav button, #send { border: 1px solid #c9d3df; background: white; border-radius: 16px;
       padding: 6px 12px; font-size: 13px; cursor: pointer; }
nav button:hover, #send:hover { background: #eef4fc; }
form { display: flex; gap: 8px; padding: 10px 18px 16px; }
#text { flex: 1; padding: 10px 12px; font-size: 15px; border: 1px solid #c9d3df;
        border-radius: 8px; }
"""

# Every reply is put on the page with textContent (as TEXT, never HTML):
# replies contain user data such as task and calendar titles.
SCRIPT = """
const log = document.getElementById('log');
const who = document.getElementById('who');
const input = document.getElementById('text');
let busy = false, lastNotice = 0;

function add(text, kind) {
  const div = document.createElement('div');
  div.className = 'msg ' + kind;
  div.textContent = text;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  return div;
}

async function send(text) {
  if (busy || !text.trim()) return;
  busy = true;
  add(text, 'me');
  const planning = text.trim().toLowerCase().startsWith('plan');
  const wait = add(planning ? 'Planning tomorrow with the planning agents (up to a minute)...'
                            : '...', 'bot wait');
  try {
    const r = await fetch('/api/message', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text})});
    const data = await r.json();
    wait.remove();
    add(data.reply, 'bot');
    who.textContent = data.user ? 'Talking with ' + data.user
                                : 'Not signed in: say "This is Sarah"';
  } catch (e) {
    wait.remove();
    add('Could not reach the assistant. Is python -m app.web still running?', 'note');
  }
  busy = false;
  input.focus();
}

document.getElementById('form').addEventListener('submit', (e) => {
  e.preventDefault(); const t = input.value; input.value = ''; send(t);
});
document.querySelectorAll('#quick button').forEach((b) =>
  b.addEventListener('click', () => send(b.dataset.cmd)));

async function poll() {
  try {
    const r = await fetch('/api/notices?after=' + lastNotice, {credentials: 'same-origin'});
    const data = await r.json();
    for (const n of data.notices) { add(n.text, 'note'); lastNotice = n.id; }
  } catch (e) {}
}
setInterval(poll, 30000);
add('Hello! Say "This is <name>" to start (try: this is sarah).', 'bot');
input.focus();
"""


def main(argv: list[str]) -> None:
    import uvicorn
    offline = "--offline" in argv
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else 8000
    path = argv[argv.index("--db") + 1] if "--db" in argv else str(DB_PATH)
    conn = db.connect(path, shared=True)
    if "--no-retrieval" not in argv:
        _start_retrieval(conn)
    llm = None
    if not offline:
        try:
            from app.claude_llm import ClaudeLLM
            llm = ClaudeLLM()
            print(f"Plain language is ON ({llm.model}).")
        except Exception as e:
            print(f"Plain language is OFF ({e}).")
    web = WebApp(conn, llm, _planning_agents() if llm is not None else None)

    def notices():
        while True:
            web.post_notices(datetime.now(timezone.utc))
            time.sleep(30)
    threading.Thread(target=notices, daemon=True, name="scheduler").start()
    print(f"Open http://127.0.0.1:{port} in a browser on this computer. Ctrl+C to stop.")
    uvicorn.run(build(web), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main(sys.argv[1:])
