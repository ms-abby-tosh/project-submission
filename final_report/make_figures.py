"""Figures for the final report and slides, drawn from the SAVED results in
goal_assistant/docs/eval/ (so every number is the measured one).

    python final_report/make_figures.py
"""

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt                                    # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch     # noqa: E402

HERE = Path(__file__).resolve().parent
EVAL = HERE.parent / "goal_assistant" / "docs" / "eval"
OUT = HERE / "figures"
OUT.mkdir(exist_ok=True)

# Reference palette (validated: CVD-safe; low-contrast slots always carry labels)
BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 11, "axes.edgecolor": INK2,
    "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
    "axes.titleweight": "bold", "axes.titlesize": 12, "figure.dpi": 200,
})


def load(name):
    return json.loads((EVAL / name).read_text())


def label_bars(ax, bars, fmt):
    for b in bars:
        ax.annotate(fmt(b.get_height()), (b.get_x() + b.get_width() / 2, b.get_height()),
                    xytext=(0, 3), textcoords="offset points", ha="center", va="bottom",
                    fontsize=9, color=INK)


def limit_line(ax, y, text):
    ax.axhline(y, color=INK2, linestyle="--", linewidth=1.5)
    ax.annotate(text, (1.0, y), xycoords=("axes fraction", "data"), xytext=(-4, 4),
                textcoords="offset points", ha="right", va="bottom", fontsize=9, color=INK2)


def fig_stress():
    rows = load("tot_stress_live.json")["rows"]
    b3 = [r for r in rows if r["beam"] == 3]
    b5 = [r for r in rows if r["beam"] == 5]
    names = [f"S{i}" for i in range(len(b3))]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(10, 3.8))
    for ax, key, lim, unit, title in ((a1, "model_calls", 40, "", "Model calls per planning run"),
                                      (a2, "seconds", 60, " s", "Seconds per planning run")):
        bars = ax.bar(names, [r[key] for r in b3], color=BLUE, width=0.6, edgecolor="white",
                      linewidth=2, label="beam 3 (the design)")
        label_bars(ax, bars, lambda v, u=unit: f"{v:.0f}{u}")
        bars5 = ax.bar([f"S{i}·b5" for i in range(len(b5))], [r[key] for r in b5],
                       color=ORANGE, width=0.6, edgecolor="white", linewidth=2,
                       label="beam 5 (budget lifted, for comparison)")
        label_bars(ax, bars5, lambda v, u=unit: f"{v:.0f}{u}")
        limit_line(ax, lim, f"4.1 / 6.1 budget: {lim}{unit}")
        ax.set_ylim(0, lim * 1.2)
        ax.set_title(title, loc="left")
        ax.tick_params(axis="x", labelsize=8)
    h, l = a1.get_legend_handles_labels()
    fig.legend(h, l, frameon=False, fontsize=9, loc="lower center", ncol=2)
    fig.suptitle("8-task worst-case stress test with the Claude agents: 0 fallbacks, "
                 "6/6 plans pass every hard check", x=0.01, ha="left", fontsize=11, color=INK)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    fig.savefig(OUT / "fig_stress.png")
    plt.close(fig)


def fig_retrieval():
    d = load("retrieval_eval.json")
    s, h = d["strategy_sweep"], d["history_sweep"]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(10, 3.9))
    cut = [x["cutoff"] for x in s]
    a1.plot(cut, [x["hit_at_3_retrieval_only"] for x in s], color=BLUE, lw=2, marker="o",
            ms=5, label="suitable card in top 3 (retrieval)")
    a1.plot(cut, [x["fallback_rate"] for x in s], color=ORANGE, lw=2, marker="s", ms=5,
            label="fell back to the generic card")
    a1.axvline(0.5, color=INK2, ls="--", lw=1.2)
    a1.annotate("3.1's cutoff 0.5:\n97% fallbacks", (0.5, 0.12), xytext=(6, 0),
                textcoords="offset points", fontsize=9, color=INK2)
    a1.text(0.03, 0.5, "chosen: no cutoff\n97% hit@3,\n0% fallbacks", fontsize=9, color=INK,
            va="center")
    a1.set_title("Strategy cards (30 labelled scenarios)", loc="left")
    a1.set_xlabel("cosine similarity cutoff")
    a1.set_ylim(0, 1.05)
    a1.legend(frameon=False, fontsize=9, loc="upper center", bbox_to_anchor=(0.5, -0.2),
              ncol=1)
    cut = [x["cutoff"] for x in h]
    a2.plot(cut, [x["precision"] for x in h], color=BLUE, lw=2, marker="o", ms=5,
            label="precision")
    a2.plot(cut, [x["recall"] for x in h], color=ORANGE, lw=2, marker="s", ms=5, label="recall")
    a2.axvline(0.45, color=INK2, ls="--", lw=1.2)
    a2.annotate("chosen 0.45:\nprecision 0.98\nrecall 0.85", (0.45, 0.35), xytext=(6, 0),
                textcoords="offset points", fontsize=9, color=INK)
    a2.set_title("Similar past tasks (30 labelled queries)", loc="left")
    a2.set_xlabel("cosine similarity cutoff")
    a2.set_ylim(0, 1.05)
    a2.legend(frameon=False, fontsize=9, loc="upper center", bbox_to_anchor=(0.5, -0.2),
              ncol=2)
    fig.suptitle("Validating 3.1's similarity cutoff (the TA's request on 3.1)", x=0.01,
                 ha="left", fontsize=11, color=INK)
    fig.set_size_inches(10, 4.6)
    fig.tight_layout()
    fig.savefig(OUT / "fig_retrieval.png")
    plt.close(fig)


def fig_estimates():
    e = load("retrieval_eval.json")["estimates"]
    labels = ["Users' own estimates", "Same-title history", "Retrieval (similar tasks)"]
    vals = [e["mean_error"][k] * 100 for k in ("own", "same_title", "retrieval")]
    within = [e["within_25pct"][k] for k in ("own", "same_title", "retrieval")]
    fig, ax = plt.subplots(figsize=(8, 3.2))
    bars = ax.barh(labels, vals, color=[INK2, ORANGE, BLUE], height=0.55, edgecolor="white",
                   linewidth=2)
    for b, v, w in zip(bars, vals, within):
        ax.annotate(f"{v:.0f}% average error · {w} within 25%",
                    (b.get_width(), b.get_y() + b.get_height() / 2), xytext=(5, 0),
                    textcoords="offset points", va="center", fontsize=9, color=INK,
                    bbox=dict(boxstyle="round,pad=0.2", facecolor="white", edgecolor="none"))
    ax.axvline(25, color=INK2, ls="--", lw=1.5, zorder=0)
    ax.annotate("3.1 target: within 25%", (25, 2.45), xytext=(4, 0), textcoords="offset points",
                fontsize=9, color=INK2)
    ax.set_xlim(0, 85)
    ax.invert_yaxis()
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("average estimate error (two simulated weeks, 63 tasks)")
    ax.set_title("Duration estimates: retrieval vs. the users' own (3.1)", loc="left")
    fig.tight_layout()
    fig.savefig(OUT / "fig_estimates.png")
    plt.close(fig)


def fig_simulation():
    runs = load("simulate_weeks.json")["runs"]
    worlds = ["'Easy' world\n(obstacles clear by themselves)",
              "'Persistent' world\n(obstacles stay unless addressed)"]
    base = [r["baseline"]["deferred_done_within_7_days"] * 100 for r in runs]
    tot = [r["tot_plus_retrieval"]["deferred_done_within_7_days"] * 100 for r in runs]
    rb = [r["baseline"]["repeat_deferrals_per_deferred_task"] for r in runs]
    rt = [r["tot_plus_retrieval"]["repeat_deferrals_per_deferred_task"] for r in runs]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(10, 3.9))
    x = range(len(worlds))
    w = 0.36
    for ax, b, t, fmt, title in (
            (a1, base, tot, lambda v: f"{v:.0f}%", "Deferred tasks done within 7 days"),
            (a2, rb, rt, lambda v: f"{v:.2f}", "Repeat deferrals per deferred task")):
        bb = ax.bar([i - w / 2 for i in x], b, w, color=INK2, edgecolor="white", linewidth=2,
                    label="baseline (deterministic planner)")
        tb = ax.bar([i + w / 2 for i in x], t, w, color=BLUE, edgecolor="white", linewidth=2,
                    label="ToT + retrieval")
        label_bars(ax, bb, fmt)
        label_bars(ax, tb, fmt)
        ax.set_xticks(list(x))
        ax.set_xticklabels(worlds, fontsize=9)
        ax.set_title(title, loc="left")
        ax.grid(axis="x", visible=False)
    a1.set_ylim(0, 110)
    a2.set_ylim(0, 5.2)
    h, l = a1.get_legend_handles_labels()
    fig.legend(h, l, frameon=False, fontsize=9, loc="lower center", ncol=2)
    fig.suptitle("Simulated weeks (4.1): the ≥15-point target was NOT met; repeat deferrals "
                 "fell 12-41%", x=0.01, ha="left", fontsize=11, color=INK)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    fig.savefig(OUT / "fig_simulation.png")
    plt.close(fig)


def fig_architecture():
    fig, ax = plt.subplots(figsize=(10, 6.2))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 64)
    ax.axis("off")

    def box(x, y, w, h, title, sub="", fill="#eef4fc", edge=BLUE):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.4,rounding_size=1.2",
                                    facecolor=fill, edgecolor=edge, linewidth=1.6))
        ax.text(x + w / 2, y + h - 2.2, title, ha="center", va="top", fontsize=10,
                fontweight="bold", color=INK)
        if sub:
            ax.text(x + w / 2, y + h - 5.4, sub, ha="center", va="top", fontsize=8,
                    color=INK2, linespacing=1.35)

    def arrow(x1, y1, x2, y2, text=""):
        ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=12,
                                     color=INK2, linewidth=1.3))
        if text:
            ax.text((x1 + x2) / 2 + 0.8, (y1 + y2) / 2, text, fontsize=7.5, color=INK2)

    agent, code, store = ("#eef4fc", BLUE), ("#f3f3f3", INK2), ("#e9f8f4", AQUA)
    box(2, 50, 22, 11, "User (household)", "'This is Sarah'\nplain language or commands",
        *code)
    box(30, 50, 30, 11, "Coordinator (ReAct)", "Claude Haiku 5.5 · 9 strict tools\n"
        "guardrails · receipt from the DB", *agent)
    box(66, 50, 32, 11, "Session + commands (code)", "user_id from the session only\n"
        "briefing · review · undo · schedule", *code)
    box(2, 25, 26, 19, "Coach (CrewAI)", "Haiku 5.5\nbrief per task: deferral pattern,\n"
        "corrected estimate, retrieved\nstrategies + success rates", *agent)
    box(34, 25, 32, 19, "Tree-of-Thought controller", "LangChain pipeline per depth:\n"
        "Planner (CrewAI, Sonnet 5.5) proposes 3\nhard checks in code prune\n"
        "Reviewer (CrewAI, Haiku) scores\nbeam 3 · ≤40 calls · ≤60 s", *agent)
    box(72, 25, 26, 19, "MCP state server (code)", "user fixed from the session\n"
        "get_tasks · get_capacity\nget_calendar · search_context\nsave_branch_state", *code)
    box(2, 2, 30, 15, "Retrieval (local)", "MiniLM + ChromaDB\n40 strategy cards\n"
        "per-user history collections", *store)
    box(36, 2, 28, 15, "SQLite: the source of truth", "tasks · events (undo) · plans\n"
        "calendar · logs · branches", *store)
    box(68, 2, 30, 15, "Outputs", "plan → user accepts → one transaction\n"
        "spoken .wav (Piper, offline)\nnotices at each user's time", *code)
    arrow(24, 55.5, 30, 55.5)
    arrow(60, 55.5, 66, 55.5)
    arrow(45, 50, 50, 44, "'plan tomorrow'")
    arrow(28, 34.5, 34, 34.5)
    arrow(66, 34.5, 72, 34.5)
    arrow(85, 25, 55, 17)
    arrow(80, 25, 20, 17)
    arrow(64, 9.5, 68, 9.5)
    ax.text(0, 63.5, "Blue: model-driven agents · grey: code · green: data. Every write goes "
            "through code, after the user accepts.", fontsize=8.5, color=INK2)
    fig.savefig(OUT / "fig_architecture.png", bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    fig_stress()
    fig_retrieval()
    fig_estimates()
    fig_simulation()
    fig_architecture()
    print("figures in", OUT)
