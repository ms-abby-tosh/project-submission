"""Milestone 4b: the Claude adapter, tested OFFLINE with a fake client.

No network, no API key, no cost. The live check is `python -m app.llm_check`.
"""

import json
from types import SimpleNamespace as NS

import anthropic
import httpx2
import pytest

from app import db
from app.agent import FALLBACK_REPLY, run_turn
from app.claude_llm import (DEFAULT_MODEL, REFUSAL_TEXT, CallRecord, ClaudeLLM,
                            from_api_response, to_api_messages)
from app.llm import LLMError
from app.session import Session
from app.tools import tool_specs

TODAY = "2026-11-17"
REQ = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def usage(i=100, o=20, read=0, write=0):
    return NS(input_tokens=i, output_tokens=o, cache_read_input_tokens=read,
              cache_creation_input_tokens=write)


def text_block(t):
    return NS(type="text", text=t)


def tool_block(id_, name, args):
    return NS(type="tool_use", id=id_, name=name, input=args)


def thinking_block():
    return NS(type="thinking", thinking="", signature="sig")


def response(*blocks, stop="end_turn"):
    return NS(content=list(blocks), stop_reason=stop, usage=usage(), _request_id="req_1")


class FakeClient:
    """Stands in for anthropic.Anthropic(); records each request."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


# ---------- Message translation ----------

def test_user_and_plain_assistant_messages():
    assert to_api_messages([{"role": "user", "content": "hi"},
                            {"role": "assistant", "content": "hello"}]) == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": [{"type": "text", "text": "hello"}]}]


def test_raw_assistant_content_is_sent_back_unchanged():
    raw = [thinking_block(), tool_block("t1", "get_tasks", {})]
    out = to_api_messages([{"role": "user", "content": "x"},
                           {"role": "assistant", "content": "", "raw": raw,
                            "tool_calls": [{"id": "t1", "name": "get_tasks", "args": {}}]}])
    assert out[1]["content"] is raw            # same object: thinking kept intact


def test_tool_results_from_one_step_share_one_user_message():
    out = to_api_messages([
        {"role": "user", "content": "x"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "name": "get_tasks", "args": {}},
            {"id": "b", "name": "get_goals", "args": {}}]},
        {"role": "tool", "tool_call_id": "a", "name": "get_tasks", "content": "{}"},
        {"role": "tool", "tool_call_id": "b", "name": "get_goals", "content": "{}",
         "is_error": True},
    ])
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[1]["content"][0] == {"type": "tool_use", "id": "a", "name": "get_tasks",
                                    "input": {}}
    assert out[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "a", "content": "{}"},
        {"type": "tool_result", "tool_use_id": "b", "content": "{}", "is_error": True}]


def test_unknown_role_is_a_bug():
    with pytest.raises(ValueError):
        to_api_messages([{"role": "system", "content": "x"}])


# ---------- Reading replies ----------

def test_reply_read_by_block_type_even_after_thinking():
    r = from_api_response(response(thinking_block(), text_block("All done.")))
    assert r.text == "All done." and r.tool_calls == [] and r.raw is not None


def test_tool_calls_are_extracted():
    r = from_api_response(response(text_block("Let me check."),
                                   tool_block("t1", "get_tasks", {"day": "today"}),
                                   stop="tool_use"))
    assert r.text == "Let me check."
    assert [(c.id, c.name, c.args) for c in r.tool_calls] == [("t1", "get_tasks",
                                                               {"day": "today"})]


def test_refusal_becomes_a_polite_reply():
    r = from_api_response(response(stop="refusal"))
    assert r.text == REFUSAL_TEXT and r.tool_calls == []


def test_cut_off_reply_is_an_error():
    with pytest.raises(LLMError, match="cut off"):
        from_api_response(response(text_block("half"), stop="max_tokens"))


# ---------- The request ----------

def test_request_shape():
    client = FakeClient([response(text_block("hi"))])
    llm = ClaudeLLM(client=client)
    llm.respond("SYSTEM", [{"role": "user", "content": "hello"}], tool_specs())
    req = client.requests[0]
    assert req["model"] == DEFAULT_MODEL == "claude-haiku-5-5"
    assert req["system"] == "SYSTEM" and len(req["tools"]) == 9
    assert req["output_config"] == {"effort": "medium"}
    assert "temperature" not in req          # rejected by Haiku 5.5
    assert "user_id" not in json.dumps(req["tools"])


def test_model_and_effort_can_be_changed_without_code(monkeypatch):
    monkeypatch.setenv("GOAL_ASSISTANT_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("GOAL_ASSISTANT_EFFORT", "low")
    llm = ClaudeLLM(client=FakeClient([]))
    assert (llm.model, llm.effort) == ("claude-sonnet-5-5", "low")


def test_each_call_is_recorded_with_cost():
    llm = ClaudeLLM(client=FakeClient([response(text_block("hi"))]))
    llm.respond("S", [{"role": "user", "content": "x"}], [])
    rec = llm.calls[0]
    assert (rec.input_tokens, rec.output_tokens, rec.request_id) == (100, 20, "req_1")
    assert rec.cost_usd == pytest.approx((100 * 0.10 + 20 * 0.50) / 1e6)


def test_cost_counts_cache_reads_and_writes():
    rec = CallRecord("m", 1.0, 0, 0, cache_read_tokens=1000, cache_write_tokens=1000,
                     stop_reason="end_turn", request_id=None)
    assert rec.cost_usd == pytest.approx((1000 * 0.01 + 1000 * 0.125) / 1e6)


@pytest.mark.parametrize("error, expect", [
    (anthropic.AuthenticationError("x", response=httpx2.Response(401, request=REQ),
                                   body=None), "API key rejected"),
    (anthropic.NotFoundError("x", response=httpx2.Response(404, request=REQ),
                             body=None), "not found"),
    (anthropic.RateLimitError("x", response=httpx2.Response(429, request=REQ),
                              body=None), "Rate limited"),
    (anthropic.BadRequestError("bad field", response=httpx2.Response(400, request=REQ),
                               body=None), "bad field"),
    (anthropic.InternalServerError("x", response=httpx2.Response(500, request=REQ),
                                   body=None), "API error 500"),
    (anthropic.APIConnectionError(request=REQ), "Couldn't reach"),
    (anthropic.APITimeoutError(request=REQ), "Couldn't reach"),
])
def test_api_errors_become_llm_errors(error, expect):
    llm = ClaudeLLM(client=FakeClient([error]))
    with pytest.raises(LLMError, match=expect):
        llm.respond("S", [{"role": "user", "content": "x"}], [])


# ---------- The full loop through the adapter ----------

@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def test_full_turn_through_the_adapter(conn):
    alex = db.add_user(conn, "Alex")
    tid = db.add_task(conn, alex, "Morning run", TODAY, 30)
    s = Session(conn)
    s.switch_user("Alex")
    client = FakeClient([
        response(thinking_block(), tool_block("t1", "complete_task", {"task_id": tid}),
                 stop="tool_use"),
        response(text_block("Nice, your run is done.")),
    ])
    r = run_turn("finished my run", s, conn, TODAY, ClaudeLLM(client=client))
    assert r.reply.endswith("What changed:\n  - Marked 'Morning run' done")
    second = client.requests[1]["messages"]
    assert second[1]["content"][0].type == "thinking"          # sent back as-is
    result = second[2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "t1"
    assert json.loads(result["content"])["ok"] is True


def test_api_down_means_the_friendly_fallback(conn):
    db.add_user(conn, "Alex")
    s = Session(conn)
    s.switch_user("Alex")
    llm = ClaudeLLM(client=FakeClient([anthropic.APIConnectionError(request=REQ)]))
    r = run_turn("hello", s, conn, TODAY, llm)
    assert r.reply == FALLBACK_REPLY
    assert r.trace == ["Model error: Couldn't reach the API (network or timeout)"]
