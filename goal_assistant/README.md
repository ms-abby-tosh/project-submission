# Goal Assistant

A multi-user personal accountability assistant for a household (Carnegie AI Agents
Program capstone, Personal Assistant option). All data is synthetic.

The repository overview is in `../README.md`; the full design and build history is in `docs/BUILD_LOG.md`; the final report is in
`../final_report/`.

## Setup (Python 3.12)

```
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt            # from the project root
cd goal_assistant
```

Optional pieces:
- **Claude (plain language and the planning agents):** put your own key in
  `goal_assistant/.env` as `ANTHROPIC_API_KEY=...` (never commit this file). Without
  it, every exact command and all tests still work (`--offline`).
- **Speech output:** `python -m piper.download_voices --download-dir voices en_US-lessac-medium`
- The local embedding model for retrieval downloads itself on first use (~80 MB).

## Run

```
rm -f goal_assistant.db && python -m app.seed   # synthetic users Alex, Sarah, Michael (+ calendars)
python -m app.cli --trace                        # --offline, --voice, --no-retrieval
python -m app.demo_run                           # the demo, step by step, on a fresh copy
python -m app.web                                # a simple chat page: http://127.0.0.1:8000
```

Start with `this is sarah`, then `briefing`, `goal 1`, `plan tomorrow`, `accept`, `undo`,
or plain language such as "the second one is blocked, move it to monday". Type `help` for
all commands.

## Tests and evaluations

```
python -m pytest -q                    # 855 tests (no network, no cost)
python -m pytest -m isolation -q       # 183 privacy and injection attacks
python -m app.security_report          # developer view: alerts, pauses, monitoring
python -m app.retrieval_eval           # free: retrieval quality, cutoff sweep, estimates
python -m app.simulate_weeks           # free: ToT + retrieval vs. the baseline
python -m app.tot_stress code 200      # free: 8-task stress test with code agents
python -m app.evaluate --effort medium --holdout   # live: plain-language accuracy (~$0.03)
python -m app.planner_check Sarah      # live: one planning run with every branch (~$0.03)
```

Saved results are in `docs/eval/`.

## Layout

- `app/` - the application (44 modules): `db.py` (SQLite, the source of truth),
  `session.py`, `cli.py`, `agent.py` + `tools.py` (the Coordinator), `tot*.py`,
  `coach.py`, `mcp_state.py` (the Tree-of-Thought planner, its CrewAI agents and the MCP
  state server), `retrieval.py` + `strategies.py`, `calendar_data.py`, `scheduler.py`,
  `undo.py`, `tts.py`, and the evaluation scripts.
- `tests/` - 33 test files.
- `docs/` - the build log, evaluation results, and a spoken briefing sample.
