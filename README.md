# Goal Assistant

**A multi-agent personal accountability assistant for a household.** This is the final capstone for the Carnegie AI Agents Program (Personal Assistant option). All data is synthetic: the users are Alex, Sarah and Michael.

Repository: https://github.com/ms-abby-tosh/project-submission

Goal Assistant turns each person's goals into daily tasks and runs the daily loop on its own: evening planning, a morning briefing, recording what gets done, an evening review and carry-forward. It also records why tasks are deferred and adapts its suggestions to those reasons. The core design rule is that **the database is the source of truth; the language model only understands and communicates, and code validates and executes every action.**

- **Daytime:** a ReAct *Coordinator* agent (Claude Haiku 5.5) with 9 validated tools. Exact commands bypass the model.
- **Evening planning:** a Tree-of-Thought beam search. A *Coach*, *Planner* (Claude Sonnet 5.5) and *Reviewer* are built as CrewAI agents under a LangChain controller, and they reach the data only through an MCP state server.
- **Retrieval:** local MiniLM embeddings + ChromaDB over 40 strategy cards and each user's own past tasks.
- **Safety:** per-user isolation enforced in code (183/183 attacks blocked), plans saved only after the user accepts, undo, and an isolation pause with developer resume.

## Where to look

| What | Where |
|---|---|
| Final technical report (PDF) | [`final_report/Final_Report_Goal_Assistant.pdf`](final_report/Final_Report_Goal_Assistant.pdf) |
| Presentation slides | [`final_report/Goal_Assistant_Slides.pdf`](final_report/Goal_Assistant_Slides.pdf) and [`speaker notes`](final_report/Goal_Assistant_Speaker_Notes.pdf) |
| Application code, tests, evaluation results | [`goal_assistant/`](goal_assistant/) (see [`goal_assistant/README.md`](goal_assistant/README.md)) |
| Full design and build history | [`goal_assistant/docs/BUILD_LOG.md`](goal_assistant/docs/BUILD_LOG.md) |
| Saved evaluation results | [`goal_assistant/docs/eval/`](goal_assistant/docs/eval/) |
| Checkpoint design submissions 1.1-6.1 | [`checkpoint_1_1/`](checkpoint_1_1/) … [`checkpoint_6_1/`](checkpoint_6_1/) |
| A complete live demo transcript | [`final_report/demo_transcript_live.pdf`](final_report/demo_transcript_live.pdf) |

## Quick start for reviewers (free, offline, no API key)

Requires **Python 3.12** (CrewAI does not support 3.14 yet).

```
git clone https://github.com/ms-abby-tosh/project-submission.git && cd project-submission
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cd goal_assistant
python -m pytest -q                       # 855 tests, no network, no cost
python -m pytest -m isolation -q          # the 183 privacy and injection attacks
python -m app.demo_run --offline          # the demo, step by step, on a fresh copy of the data
```

## Full use (with a Claude API key)

Put your own key in `goal_assistant/.env` as `ANTHROPIC_API_KEY=...`. This file is gitignored; never commit it.

```
rm -f goal_assistant.db && python -m app.seed   # synthetic users + calendars
python -m app.cli --trace                        # the assistant (--offline, --voice, --no-retrieval)
python -m app.web                                # a simple chat page at http://127.0.0.1:8000
python -m app.demo_run                           # the live demo (~5 cents)
python -m app.security_report                    # developer view: alerts, pauses, monitoring
```

Start with `this is sarah`, then try `briefing`, `goal 1`, `plan tomorrow`, `accept` and `undo`, or plain language such as "the second one is blocked, move it to monday". Type `help` for all commands. More commands, the evaluation scripts and the code layout are in [`goal_assistant/README.md`](goal_assistant/README.md).

## Not included

- No API key, databases, downloaded voice files or backups.
- The speech voice can be downloaded with `python -m piper.download_voices --download-dir voices en_US-lessac-medium` (from `goal_assistant/`).
- The embedding model downloads itself on first use.
