"""The language-model interface (Milestone 4).

The rest of the app only talks to the small `LLM` interface below, so the
model is REPLACEABLE (master spec): a scripted fake in tests (free, offline,
same result every time), the real Claude model from Step 4b.

What a model can do here is deliberately narrow. It reads the conversation
and either
  - asks for one or more TOOL CALLS (structured JSON the app validates), or
  - writes a final TEXT reply.
It never touches the database itself.

Message format (our own, simple; the 4b adapter translates it for Claude):
  {"role": "user",      "content": "I finished my run"}
  {"role": "assistant", "content": "...",
   "tool_calls": [{"id": "c1", "name": "get_tasks", "args": {}}], "raw": <provider copy>}
  {"role": "tool",      "tool_call_id": "c1", "name": "get_tasks", "content": "<JSON>",
   "is_error": False}
"""

from dataclasses import dataclass, field
from typing import Callable, Protocol, Sequence


@dataclass(frozen=True)
class ToolCall:
    id: str            # matches the tool result to the request
    name: str          # e.g. "complete_task"
    args: dict         # e.g. {"task_id": 3}; NOT trusted, the app validates it


@dataclass(frozen=True)
class LLMReply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    # The provider's own copy of this reply (e.g. Claude's content blocks,
    # including its "thinking" blocks). Within one turn it must be sent back
    # UNCHANGED, so the agent keeps it next to our simple version.
    raw: object | None = None


class LLMError(Exception):
    """The model could not be reached or answered with nonsense."""


class LLM(Protocol):
    def respond(self, system: str, messages: list[dict],
                tools: list[dict]) -> LLMReply: ...


# ---------- The fake model used by tests and the offline demo ----------

Step = LLMReply | Callable[[list[dict]], LLMReply]


class FakeLLM:
    """Plays back a script, one step per call to respond().

    A step is either a fixed LLMReply, or a function that looks at the
    messages so far (e.g. the last tool result) and decides what to reply,
    which lets a test act like a model that reads its observations.
    `seen` keeps a copy of every message list the "model" received, so tests
    can check exactly what data was sent to it (privacy).
    """

    def __init__(self, script: Sequence[Step]):
        self._script = list(script)
        self.seen: list[list[dict]] = []

    def respond(self, system: str, messages: list[dict],
                tools: list[dict]) -> LLMReply:
        self.seen.append([dict(m) for m in messages])
        if not self._script:
            raise LLMError("FakeLLM script ran out of steps.")
        step = self._script.pop(0)
        return step(messages) if callable(step) else step


def call(name: str, call_id: str = "c1", **args) -> LLMReply:
    """Shorthand for scripts: call("complete_task", task_id=3)."""
    return LLMReply(tool_calls=[ToolCall(call_id, name, args)])


def say(text: str) -> LLMReply:
    """Shorthand for scripts: the model's final words."""
    return LLMReply(text=text)
