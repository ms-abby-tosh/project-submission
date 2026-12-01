"""The real model: Claude, through the official Anthropic SDK (Milestone 4b).

It fits the same small `LLM` interface as the FakeLLM, so nothing else in
the app changes. Its only jobs:
  1. translate our simple messages into the Claude API's format and back,
  2. turn every API problem into an LLMError, so the agent falls back to
     "exact commands still work" instead of crashing,
  3. note tokens, time and cost of each call (6.1 monitoring; saved to the
     database from Step 4d).

The API key is read from goal_assistant/.env (ANTHROPIC_API_KEY=...), never
written in code. The model never sees a user_id: tools don't take one.
"""

import os
import time
from dataclasses import dataclass
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from app.llm import LLMError, LLMReply, ToolCall

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

DEFAULT_MODEL = "claude-haiku-5-5"   # chosen by the user, 19 Nov 2026
DEFAULT_EFFORT = "medium"            # Haiku 5.5's default, set explicitly; 4e compares levels
MAX_TOKENS = 4096                    # room for thinking + a short reply
TIMEOUT_SECONDS = 30
MAX_RETRIES = 2                      # the SDK retries network errors, 429 and 5xx

# Prices per million tokens for Claude Haiku 5.5 (prompts up to 100K tokens)
PRICE_IN, PRICE_OUT = 0.10, 0.50

REFUSAL_TEXT = ("Sorry, I can't help with that request. "
                "Exact commands still work: type 'help' for the list.")


@dataclass(frozen=True)
class CallRecord:
    """One API call, for monitoring (6.1: calls, latency, fallbacks)."""
    model: str
    seconds: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    stop_reason: str | None
    request_id: str | None

    @property
    def cost_usd(self) -> float:
        # Reading from the cache costs 0.1x the input price, writing to it 1.25x.
        return (self.input_tokens * PRICE_IN
                + self.cache_read_tokens * PRICE_IN * 0.1
                + self.cache_write_tokens * PRICE_IN * 1.25
                + self.output_tokens * PRICE_OUT) / 1_000_000


# ---------- Translating messages (pure functions, easy to test) ----------

def to_api_messages(messages: list[dict]) -> list[dict]:
    """Our format -> the Claude API's format.

    - an assistant step is sent back exactly as Claude wrote it (`raw`),
      which keeps its thinking blocks valid; older chat memory is plain text
    - tool results go back as `tool_result` blocks, and results from the
      same step share ONE user message, as the API expects
    """
    out: list[dict] = []
    for m in messages:
        role = m["role"]
        if role == "user":
            out.append({"role": "user", "content": m["content"]})
        elif role == "assistant":
            if m.get("raw") is not None:
                content = m["raw"]
            else:
                content = []
                if m.get("content"):
                    content.append({"type": "text", "text": m["content"]})
                for tc in m.get("tool_calls") or []:
                    content.append({"type": "tool_use", "id": tc["id"],
                                    "name": tc["name"], "input": tc["args"]})
            if content:
                out.append({"role": "assistant", "content": content})
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"],
                     "content": m["content"]}
            if m.get("is_error"):
                block["is_error"] = True
            last = out[-1] if out else None
            if (last and last["role"] == "user" and isinstance(last["content"], list)
                    and all(b.get("type") == "tool_result" for b in last["content"])):
                last["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        else:
            raise ValueError(f"Unknown message role {role!r}")
    return out


def from_api_response(response) -> LLMReply:
    """Claude's reply -> our LLMReply. Blocks are read by TYPE, not position
    (a reply can start with thinking blocks)."""
    if response.stop_reason == "refusal":
        return LLMReply(text=REFUSAL_TEXT)
    if response.stop_reason == "max_tokens":
        raise LLMError("The model's reply was cut off (max_tokens).")
    texts, calls = [], []
    for block in response.content:
        if block.type == "text":
            texts.append(block.text)
        elif block.type == "tool_use":
            args = block.input if isinstance(block.input, dict) else {}
            calls.append(ToolCall(block.id, block.name, args))
    return LLMReply(text="\n".join(t for t in texts if t).strip(),
                    tool_calls=calls, raw=response.content)


# ---------- The client ----------

class ClaudeLLM:
    def __init__(self, model: str | None = None, effort: str | None = None,
                 client=None):
        if client is None:
            load_dotenv(ENV_FILE)                # does NOT overwrite real env vars
        self.model = model or os.environ.get("GOAL_ASSISTANT_MODEL", DEFAULT_MODEL)
        self.effort = effort or os.environ.get("GOAL_ASSISTANT_EFFORT", DEFAULT_EFFORT)
        self.calls: list[CallRecord] = []
        if client is not None:                   # tests pass a fake client
            self._client = client
            return
        try:
            self._client = anthropic.Anthropic(timeout=TIMEOUT_SECONDS,
                                               max_retries=MAX_RETRIES)
        except anthropic.AnthropicError as e:
            raise LLMError(f"Couldn't set up the Claude client ({e}). Is "
                           f"ANTHROPIC_API_KEY in {ENV_FILE}?") from e

    def respond(self, system: str, messages: list[dict],
                tools: list[dict]) -> LLMReply:
        start = time.monotonic()
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=system,
                tools=tools,
                messages=to_api_messages(messages),
                output_config={"effort": self.effort},
                cache_control={"type": "ephemeral"},   # reuse the tool list cheaply
            )
        # Most specific first, so each problem gets a clear developer message.
        except anthropic.AuthenticationError as e:
            raise LLMError("API key rejected: check goal_assistant/.env") from e
        except anthropic.PermissionDeniedError as e:
            raise LLMError("API key not allowed to use this model") from e
        except anthropic.NotFoundError as e:
            raise LLMError(f"Model {self.model!r} not found") from e
        except anthropic.RateLimitError as e:
            raise LLMError("Rate limited or out of credit: try again shortly") from e
        except anthropic.BadRequestError as e:
            raise LLMError(f"Request rejected by the API: {e.message}") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"API error {e.status_code}") from e
        except anthropic.APIConnectionError as e:   # includes timeouts
            raise LLMError("Couldn't reach the API (network or timeout)") from e

        usage = response.usage
        self.calls.append(CallRecord(
            model=self.model,
            seconds=round(time.monotonic() - start, 2),
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            stop_reason=response.stop_reason,
            request_id=getattr(response, "_request_id", None),
        ))
        return from_api_response(response)
