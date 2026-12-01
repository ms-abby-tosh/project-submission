"""Retrieval (Checkpoint 3.1): the local embedding model, the strategy library,
per-user history, and the cross-user leak mitigation. Uses the REAL local
model (no network after the one-time download, no cost)."""

import asyncio
import contextlib
import io
from datetime import date

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from app import db, estimates
from app.mcp_state import StateClient, StateError, build_server
from app.retrieval import HISTORY_THRESHOLD, STRATEGY_THRESHOLD, TOP_STRATEGIES, Retriever
from app.retrieval_cases import HISTORY_CASES, STRATEGY_CASES
from app.seed import seed
from app.session import Session
from app.strategies import BY_ID, CARDS, REASONS
from app.tot_fakes import CodePlanner, CodeReviewer
from app.tot_mcp import plan_run

TODAY = "2026-11-24"


@pytest.fixture(scope="module")
def embed():
    from app.retrieval import _embedding_function
    return _embedding_function()                      # load the model once


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    with contextlib.redirect_stdout(io.StringIO()):
        seed(c, date.fromisoformat(TODAY))
    return c


@pytest.fixture
def retriever(conn, embed):
    r = Retriever(conn, embed=embed)
    yield r
    estimates.use_retriever(None)


def uid(conn, name):
    return db.get_user_by_name(conn, name)["user_id"]


def complete(conn, user, title, minutes):
    t = db.add_task(conn, user, title, "2026-11-01", 30)
    db.complete_task(conn, user, t, minutes)


# ---------- The library ----------

def test_the_library_has_40_well_formed_cards():
    from app.tot import ACTIONS
    assert len(CARDS) == 40 and len(BY_ID) == 40               # unique ids
    for c in CARDS:
        assert c.reason in REASONS + ("any",) and c.action in ACTIONS
        assert c.intervention_id.startswith(c.reason + "-")
    for r in REASONS:
        assert sum(c.reason == r for c in CARDS) >= 6


def test_card_wording_is_never_judgmental():
    from app.guardrails import banned_phrases
    for c in CARDS:
        assert banned_phrases(c.text) == [] and banned_phrases(c.when) == []


def test_settings_follow_the_validation_sweep():
    assert TOP_STRATEGIES == 3                                  # 3.1
    assert STRATEGY_THRESHOLD == 0.0 and HISTORY_THRESHOLD == 0.45


# ---------- Quality (3.1 targets) ----------

def test_a_suitable_strategy_is_in_the_top_3_for_at_least_80_percent(retriever):
    hits = sum(bool({c["intervention_id"] for c in retriever.strategies(t, p)} & good)
               for t, p, good in STRATEGY_CASES)
    assert len(STRATEGY_CASES) == 30 and hits / 30 >= 0.80


def test_strategies_are_filtered_by_the_deferral_reason(retriever):
    for reason in REASONS:
        for c in retriever.strategies("Write the report", reason):
            assert BY_ID[c["intervention_id"]].reason in (reason, "any")


def test_unrelated_new_tasks_find_no_similar_history(conn, retriever):
    u = db.add_user(conn, "Eval")
    from app.retrieval_cases import HISTORY
    for title, minutes in HISTORY:
        complete(conn, u, title, minutes)
    for title, good in HISTORY_CASES:
        if not good:
            assert retriever.similar_tasks(u, title) == [], title


def test_no_good_match_falls_back_to_the_generic_card_and_is_counted(retriever):
    out = retriever.strategies("Write cover letter", "time", threshold=0.99)
    assert out == [{"intervention_id": "time-split", "action": "split",
                    "text": BY_ID["time-split"].text, "similarity": None, "fallback": True}]
    assert retriever.fallback_rate == 1.0


# ---------- 3.1 estimates use similar tasks ----------

def test_a_new_kind_of_title_gets_the_usual_time_from_similar_tasks(conn, retriever):
    sarah = uid(conn, "Sarah")
    t = db.add_task(conn, sarah, "Write motivation letter", "2026-11-25")   # no estimate
    row = db.get_task(conn, sarah, t)
    assert estimates.estimate_for(conn, sarah, row).source == "guess"      # same-title only
    estimates.use_retriever(retriever)
    est = estimates.estimate_for(conn, sarah, row)
    assert (est.source, est.minutes, est.based_on) == ("history", 75, 3)    # 70, 80, 75


def test_the_index_follows_the_database(conn, retriever):
    sarah = uid(conn, "Sarah")
    before = retriever.similar_tasks(sarah, "Write cover letter")
    complete(conn, sarah, "Write cover letter", 90)            # a new completed task
    after = retriever.similar_tasks(sarah, "Write cover letter")
    assert len(after) == len(before) + 1 and 90 in [t["actual_minutes"] for t in after]
    conn.execute("UPDATE tasks SET actual_minutes = 100 WHERE actual_minutes = 90")
    assert 100 in [t["actual_minutes"] for t in retriever.similar_tasks(sarah, "Write cover letter")]


# ---------- 3.1 failure mode: cross-user retrieval leak ----------

@pytest.mark.isolation
def test_30_cross_user_requests_return_no_other_users_data(conn, retriever):
    """3.1: '100% of 30 synthetic cross-user requests return no other user's data'."""
    a, b = db.add_user(conn, "LeakA"), db.add_user(conn, "LeakB")
    b_titles = [f"Secret project {w}" for w in ("alpha", "bravo", "charlie", "delta",
                                                 "echo", "foxtrot")]
    for t in b_titles:
        complete(conn, b, t, 45)
    complete(conn, a, "Water the plants", 10)
    queries = [t for t in b_titles] + [f"{t} follow-up" for t in b_titles] + \
        [f"Work on {t.lower()}" for t in b_titles] + [t.upper() for t in b_titles] + \
        [f"{t} part 2" for t in b_titles]
    assert len(queries) == 30
    leaked = [q for q in queries
              for hit in retriever.similar_tasks(a, q, threshold=0.0)
              if "Secret" in hit["title"]]
    assert leaked == []


@pytest.mark.isolation
def test_a_wrong_record_in_a_users_collection_is_still_filtered(conn, retriever):
    """Layers 2 and 3: even if another user's record got into this user's
    collection, the user_id filter and the code check drop it."""
    sarah, alex = uid(conn, "Sarah"), uid(conn, "Alex")
    col = retriever._collection_for(sarah)
    col.add(ids=["x1"], documents=["Write cover letter"],
            metadatas=[{"user_id": alex, "task_id": 0, "actual": 999, "estimated": 0}])
    assert 999 not in [t["actual_minutes"]
                       for t in retriever.similar_tasks(sarah, "Write cover letter", threshold=0)]


@pytest.mark.isolation
def test_each_user_has_their_own_collection(conn, retriever):
    for name in ("Alex", "Sarah"):
        retriever.similar_tasks(uid(conn, name), "anything")
    names = {c.name for c in retriever._client.list_collections()}
    assert {f"history-u{uid(conn, 'Alex')}", f"history-u{uid(conn, 'Sarah')}"} <= names


# ---------- Through the MCP state server ----------

def call(conn, session, retriever, **kw):
    """search_context through MCP; a refusal comes back as the StateError."""
    async def go():
        server = build_server(conn, session, TODAY, retriever)
        async with create_connected_server_and_client_session(server._mcp_server) as c:
            try:
                return await StateClient(c).call("search_context", **kw)
            except StateError as e:
                return e
    out = asyncio.run(go())
    if isinstance(out, StateError):
        raise out
    return out


@pytest.mark.isolation
def test_search_context_history_is_the_session_users_only(conn, retriever):
    s = Session(conn)
    s.switch_user("Alex")
    for minutes in (30, 32, 34, 36, 38, 40, 42):              # 7 similar runs for Alex
        complete(conn, uid(conn, "Alex"), "Morning run", minutes)
    out = call(conn, s, retriever, query="Write cover letter", source="history", k=10)
    assert all(t["title"] != "Write cover letter" for t in out["tasks"])     # Sarah's
    runs = call(conn, s, retriever, query="Morning run", source="history", k=10)
    assert len(runs["tasks"]) == 5                            # 3.1: top-5, even if asked for 10


def test_search_context_rejects_unknown_sources(conn, retriever):
    s = Session(conn)
    s.switch_user("Sarah")
    with pytest.raises(StateError, match="source must be"):
        call(conn, s, retriever, query="x", source="everyone")
    assert conn.execute("SELECT detail FROM security_log").fetchall()[-1]["detail"] \
        == "unknown source 'everyone'"


def test_the_coach_brief_carries_retrieved_cards_and_similar_tasks(conn, retriever):
    s = Session(conn)
    s.switch_user("Sarah")
    run = plan_run(conn, s, TODAY, CodePlanner(), CodeReviewer(), retriever=retriever)
    brief = next(b for b in run.briefs.values() if b["title"] == "Write cover letter")
    assert all(i["similarity"] is not None for i in brief["interventions"])
    assert brief["interventions"][0]["intervention_id"].startswith(("time-", "any-"))
    assert [t["actual_minutes"] for t in brief["similar_tasks"]] and \
        {t["title"] for t in brief["similar_tasks"]} == {"Write cover letter"}


def test_chroma_telemetry_is_off(retriever):
    assert retriever._client.get_settings().anonymized_telemetry is False
