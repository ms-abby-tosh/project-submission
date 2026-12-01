"""Retrieval (Checkpoint 3.1): meaning-based search, ONLY where it helps.

3.1: "Facts and numbers come from SQL; retrieval is used only for (a) a shared,
hand-written strategy library of ~40 cards and (b) per-user task-history
summaries. One chunk per card / summary; local all-MiniLM-L6-v2 + ChromaDB;
top-3 strategies filtered by defer reason, top-5 similar tasks, cosine >= the
similarity cutoff." The model runs on this machine (ONNX, through Chroma's
default embedding function), so task text never leaves the device.

Privacy (3.1 failure mode "cross-user retrieval leak"), three layers:
  1. a SEPARATE collection per user for task history,
  2. every query filtered by the session's user_id,
  3. every result re-checked in code before it is returned.
The strategy library is shared: it holds no user data.

The index is DERIVED from SQLite (the source of truth) and rebuilt for a user
whenever their completed tasks change, so it can never disagree with the DB.
"""

import sqlite3
from dataclasses import dataclass

from app.strategies import BY_ID, CARDS, REASONS

# Similarity cutoffs, VALIDATED by the sweep in app/retrieval_eval.py (3.1 TA
# feedback; 4.1: "testing cutoffs from 0.3 to 0.7"). 3.1 assumed 0.5 for both.
#  - Strategies: the deferral-reason filter does the selecting and similarity only
#    ranks. Any cutoff >= 0.3 threw most matches away (at 0.5, 97% of lookups fell
#    back to the generic card); with none, a suitable card was in the top 3 for
#    97% of the 30 labelled scenarios. So: no cutoff.
#  - Similar past tasks: best F1 at 0.45 (precision 0.98, recall 0.85, and all 5
#    "nothing similar" queries correctly empty); 0.5 had recall 0.70.
STRATEGY_THRESHOLD = 0.0
HISTORY_THRESHOLD = 0.45
THRESHOLD = HISTORY_THRESHOLD
TOP_STRATEGIES = 3       # 3.1
TOP_TASKS = 5            # 3.1
GENERIC = {"time": "time-split", "unclear": "unclear-first-step", "conflict": "conflict-move",
           "priority": "priority-lower", "blocked": "blocked-move", "mixed": "any-ask-user",
           "none": "any-schedule"}


ONNX_THREADS = 4     # measured: 37 ms per text at 4 threads vs 71-900 ms at the default


def _embedding_function():
    """all-MiniLM-L6-v2 (3.1), run locally through ONNX: Chroma's default
    embedding model, with the thread count fixed. ONNX's default (one thread
    per visible core, 32 here) fought with Chroma's own threads."""
    import os

    import onnxruntime as ort
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

    class LocalMiniLM(ONNXMiniLM_L6_V2):
        @property
        def model(self):
            if getattr(self, "_session", None) is None:
                self._download_model_if_not_exists()
                so = ort.SessionOptions()
                so.log_severity_level = 3
                so.intra_op_num_threads, so.inter_op_num_threads = ONNX_THREADS, 1
                so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                self._session = ort.InferenceSession(
                    os.path.join(self.DOWNLOAD_PATH, self.EXTRACTED_FOLDER_NAME, "model.onnx"),
                    providers=["CPUExecutionProvider"], sess_options=so)
            return self._session

    return LocalMiniLM()


@dataclass
class Retriever:
    conn: sqlite3.Connection
    threshold: float = HISTORY_THRESHOLD            # similar past tasks
    embed: object = None
    strategy_threshold: float = STRATEGY_THRESHOLD

    def __post_init__(self):
        import chromadb
        from chromadb.config import Settings
        self.embed = self.embed or _embedding_function()
        self._client = chromadb.EphemeralClient(settings=Settings(
            anonymized_telemetry=False, allow_reset=True))
        self._history: dict[int, tuple] = {}     # user_id -> (collection, fingerprint)
        self.lookups = self.fallbacks = 0        # 3.1 feedback: "no good match" rate
        self._strategies = self._client.get_or_create_collection(
            "strategies", embedding_function=self.embed, metadata={"hnsw:space": "cosine"})
        if self._strategies.count() != len(CARDS):
            self._strategies.add(
                ids=[c.intervention_id for c in CARDS],
                documents=[f"{c.when}. {c.text}" for c in CARDS],
                metadatas=[{"reason": c.reason, "action": c.action} for c in CARDS])

    # ---------- (a) the shared strategy library ----------

    def strategies(self, query: str, pattern: str, k: int = TOP_STRATEGIES,
                   threshold: float | None = None) -> list[dict]:
        """Top-k cards for a deferral pattern (time, unclear, conflict, priority,
        blocked, mixed or none). Below the cutoff -> the generic card, flagged."""
        cut = self.strategy_threshold if threshold is None else threshold
        k = max(1, min(k, TOP_STRATEGIES))
        if pattern in REASONS:
            where = {"reason": {"$in": [pattern, "any"]}}
        elif pattern == "mixed":
            where = None                              # reasons vary: look at all cards
        else:
            where = {"reason": "any"}
        r = self._strategies.query(query_texts=[query[:300]], n_results=k, where=where)
        self.lookups += 1
        out = []
        for cid, dist in zip(r["ids"][0], r["distances"][0]):
            sim = round(1 - dist, 3)
            if sim >= cut:
                c = BY_ID[cid]
                out.append({"intervention_id": cid, "action": c.action, "text": c.text,
                            "similarity": sim, "fallback": False})
        if not out:
            self.fallbacks += 1
            c = BY_ID[GENERIC.get(pattern, "any-schedule")]
            out = [{"intervention_id": c.intervention_id, "action": c.action, "text": c.text,
                    "similarity": None, "fallback": True}]
        return out

    # ---------- (b) one user's own task history ----------

    def _collection_for(self, user_id: int):
        rows = self.conn.execute(
            "SELECT t.task_id, t.title, t.actual_minutes, t.estimated_minutes, "
            "t.deferred_count, g.title AS goal FROM tasks t LEFT JOIN goals g "
            "ON g.goal_id = t.goal_id AND g.user_id = t.user_id "
            "WHERE t.user_id = ? AND t.status = 'completed' AND t.actual_minutes IS NOT NULL "
            "ORDER BY t.task_id", (user_id,)).fetchall()
        fingerprint = tuple((r["task_id"], r["actual_minutes"]) for r in rows)
        known = self._history.get(user_id)
        if known and known[1] == fingerprint:
            return known[0]
        if known and fingerprint[:len(known[1])] == known[1]:
            new = rows[len(known[1]):]                  # only additions: add just those
            known[0].add(ids=[str(r["task_id"]) for r in new],
                         documents=[r["title"] for r in new],
                         metadatas=[self._meta(user_id, r) for r in new])
            self._history[user_id] = (known[0], fingerprint)
            return known[0]
        name = f"history-u{user_id}"                 # layer 1: one collection per user
        try:
            self._client.delete_collection(name)
        except Exception:
            pass
        col = self._client.create_collection(name, embedding_function=self.embed,
                                             metadata={"hnsw:space": "cosine"})
        if rows:
            col.add(ids=[str(r["task_id"]) for r in rows],
                    # Title only: adding the goal name diluted matches (a past
                    # "Write cover letter" scored 0.49 against the same title).
                    documents=[r["title"] for r in rows],
                    metadatas=[self._meta(user_id, r) for r in rows])
        self._history[user_id] = (col, fingerprint)
        return col

    @staticmethod
    def _meta(user_id: int, r) -> dict:
        return {"user_id": user_id, "task_id": r["task_id"], "actual": r["actual_minutes"],
                "estimated": r["estimated_minutes"] or 0}

    def similar_tasks(self, user_id: int, query: str, k: int = TOP_TASKS,
                      threshold: float | None = None) -> list[dict]:
        """The user's most similar COMPLETED tasks, with their actual minutes."""
        cut = self.threshold if threshold is None else threshold
        col = self._collection_for(user_id)
        if col.count() == 0:
            return []
        r = col.query(query_texts=[query[:300]], n_results=min(k, col.count()),
                      where={"user_id": user_id})          # layer 2: filter by user
        out = []
        for doc, meta, dist in zip(r["documents"][0], r["metadatas"][0], r["distances"][0]):
            if meta.get("user_id") != user_id:              # layer 3: re-check in code
                continue
            sim = round(1 - dist, 3)
            if sim >= cut:
                out.append({"title": doc, "actual_minutes": meta["actual"],
                            "estimated_minutes": meta["estimated"] or None,
                            "similarity": sim})
        return out

    @property
    def fallback_rate(self) -> float:
        return round(self.fallbacks / self.lookups, 3) if self.lookups else 0.0
