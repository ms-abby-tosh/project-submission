"""Who is talking right now?

"This is Alex" is identification, not authentication (no passwords).
The rule: user_id ALWAYS comes from the Session, never from the LLM.
"""

import sqlite3
import time
import uuid
from typing import Callable

from app import db

TIMEOUT_SECONDS = 10 * 60  # 10 minutes of no activity -> forget the user


class NoActiveUser(Exception):
    """Raised when we don't know (or no longer know) who is talking."""


class Session:
    def __init__(self, conn: sqlite3.Connection,
                 timeout_seconds: float = TIMEOUT_SECONDS,
                 clock: Callable[[], float] = time.monotonic):
        self._conn = conn
        self._timeout = timeout_seconds
        self._clock = clock          # real clock in the app, fake clock in tests
        self._user_id: int | None = None
        self._user_name: str | None = None
        self._last_active = 0.0
        # 5.1: agent messages are tagged with a session_id. A new one each time
        # someone says who they are, so two people never share one.
        self.session_id: str | None = None
        # Short-term memory: recent conversation notes for the CURRENT user only.
        self.short_term: list[str] = []
        # The recent plain-language conversation (Milestone 4), so "move it to
        # Thursday" can refer back. Same privacy rule: cleared on switch/timeout.
        self.chat: list[dict] = []
        # The numbered list the user was last shown: {1: task_id, 2: task_id}.
        # "done 2" uses THIS, so numbers never shift under the user's feet.
        self.task_numbers: dict[int, int] = {}
        # Same idea for goals: {1: goal_id, ...} from the last 'goals' list.
        self.goal_numbers: dict[int, int] = {}
        # And for the 2.1 hierarchy, from the last 'goal N' view.
        self.objective_numbers: dict[int, int] = {}
        self.milestone_numbers: dict[int, int] = {}
        self.tree_shown = False
        # A previewed plan waiting for 'accept'. Any other command throws it away.
        self.pending_plan: object | None = None
        # Plain-language changes held for the user's 'yes' (6.1 bulk rule).
        self.pending_actions: list[dict] = []

    # ---- Changing who is talking ----

    def switch_user(self, name: str) -> str:
        """Handle "This is <name>". Returns the user's name as stored."""
        # Forget the previous person FIRST. If the new name is unknown, we
        # end up with nobody logged in, rather than the old user lingering.
        self._clear()
        row = db.get_user_by_name(self._conn, name)
        if row is None:
            raise LookupError(f"I don't know anyone called {name.strip()!r}.")
        self._user_id = row["user_id"]
        self._user_name = row["name"]
        self._last_active = self._clock()
        self.session_id = uuid.uuid4().hex[:12]
        return row["name"]

    def end(self) -> None:
        """Explicit sign-off ("Bye" / "That's all")."""
        self._clear()

    # ---- Asking who is talking ----

    def current_user_id(self) -> int:
        """The user_id every action must use. Raises NoActiveUser if unknown
        or timed out. Each successful call counts as activity."""
        if self._user_id is None:
            raise NoActiveUser("Who am I talking to? Say 'This is <name>'.")
        if self._clock() - self._last_active > self._timeout:
            self._clear()
            raise NoActiveUser("Session timed out. Please say who you are again.")
        self._last_active = self._clock()
        return self._user_id

    @property
    def user_name(self) -> str | None:
        return self._user_name

    def remember(self, note: str) -> None:
        """Add a note to short-term memory (only while someone is active)."""
        self.current_user_id()
        self.short_term.append(note)

    # ---- Internal ----

    def _clear(self) -> None:
        self._user_id = None
        self._user_name = None
        self.session_id = None
        self.short_term = []
        self.chat = []
        self.task_numbers = {}
        self.goal_numbers = {}
        self.objective_numbers = {}
        self.milestone_numbers = {}
        self.tree_shown = False
        self.pending_plan = None
        self.pending_actions = []
