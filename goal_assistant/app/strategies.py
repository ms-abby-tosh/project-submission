"""The hand-written strategy library (Checkpoint 3.1): 40 cards, one chunk each.

3.1: "a shared, hand-written strategy library of about 40 cards ... a curated,
checkable set" (no web search). Each card has:
  intervention_id  stable id, logged with every plan so outcomes can be measured
  reason           the deferral reason it suits (time, unclear, conflict,
                   priority, blocked), or "any"
  action           the planner decision it maps to (schedule, split, shrink,
                   move, lower_priority, defer)
  when             the situations it fits: THIS is what is embedded and searched
  text             the suggestion, written to inform, never to judge (TA
                   feedback on 1.1 / 2.1: deferrals are not low motivation)
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Card:
    intervention_id: str
    reason: str
    action: str
    when: str
    text: str


CARDS: tuple[Card, ...] = (
    # ---- time: not enough time ----
    Card("time-split", "time", "split",
         "a long task that never fits in one day; big writing, report, essay, project work",
         "Split it: a first part tomorrow, the rest on another day."),
    Card("time-shrink", "time", "shrink",
         "a task that keeps getting pushed because the day is full; do a smaller piece",
         "Plan a smaller first step that fits the time there is."),
    Card("time-lighter-day", "time", "move",
         "a task that needs a long uninterrupted block; a busy day with meetings",
         "Move it to a lighter day with more room around it."),
    Card("time-timebox", "time", "shrink",
         "open-ended work that expands to fill the day; research, reading, tidying",
         "Give it a fixed 25-minute timebox and stop when it ends."),
    Card("time-draft-first", "time", "split",
         "writing a cover letter, email, application or essay that takes longer than planned",
         "Write a rough first draft now and polish it in a second session."),
    Card("time-batch", "time", "schedule",
         "several small admin tasks like calls, emails, forms and payments",
         "Batch the small admin tasks together in one short block."),
    Card("time-estimate-real", "time", "schedule",
         "a task whose estimate is much lower than how long it usually takes",
         "Plan it with your usual time rather than the shorter estimate."),
    Card("time-morning", "time", "schedule",
         "important work that keeps being crowded out by later tasks in the day",
         "Put it first in the day, before other things fill the time."),
    # ---- unclear: not sure where to start ----
    Card("unclear-first-step", "unclear", "shrink",
         "a vague task where it is hard to know where to begin",
         "Plan only a first 10-15 minute step, to get started."),
    Card("unclear-split-plan", "unclear", "split",
         "a complex task that needs planning before doing; a project, a trip, a move",
         "Split it into a 'work out how' part and a 'do it' part."),
    Card("unclear-outline", "unclear", "shrink",
         "writing or a presentation with no structure yet; slides, report, proposal",
         "Start with a five-line outline before writing anything."),
    Card("unclear-list-steps", "unclear", "shrink",
         "a task with many unknown parts; sorting, organising, clearing out",
         "Spend ten minutes listing the steps, then do the first one."),
    Card("unclear-ask", "unclear", "shrink",
         "a task that needs information or instructions from someone else first",
         "Start by writing down the one question you need answered."),
    Card("unclear-example", "unclear", "shrink",
         "a form, application or document type you have not done before",
         "Look at one example or template first, then begin."),
    Card("unclear-define-done", "unclear", "schedule",
         "a task with no clear finish line; studying, practising, improving",
         "Decide what 'done' means for tomorrow, such as one chapter or one exercise."),
    Card("unclear-pair", "unclear", "schedule",
         "a hard task that is easier with someone else; homework, paperwork, repairs",
         "Do the first part together with someone who has done it before."),
    # ---- conflict: scheduling conflict ----
    Card("conflict-move", "conflict", "move",
         "a task that clashes with appointments, meetings or plans on that day",
         "Move it to a day without the clash."),
    Card("conflict-defer", "conflict", "defer",
         "a one-off clash today that will be gone tomorrow",
         "Put it on the next day, when the clash may be gone."),
    Card("conflict-other-time", "conflict", "schedule",
         "a task that clashes at one time of day but would fit earlier or later",
         "Keep it, at a different time of day."),
    Card("conflict-fixed-slot", "conflict", "move",
         "a regular activity like exercise, a lesson or practice that keeps clashing",
         "Give it a fixed weekly slot on a quieter day."),
    Card("conflict-shorter", "conflict", "shrink",
         "a task that only fits in a short gap between other commitments",
         "Do a shorter version that fits the gap."),
    Card("conflict-swap", "conflict", "move",
         "a task that clashes with family or household plans",
         "Swap it with a task planned for a less busy day."),
    # ---- priority: lower priority now ----
    Card("priority-lower", "priority", "lower_priority",
         "something that matters less than the other things this week",
         "Lower its priority so the more important things come first."),
    Card("priority-quiet-day", "priority", "move",
         "a nice-to-have task that keeps losing to urgent work",
         "Move it to a quieter day later in the week."),
    Card("priority-defer", "priority", "defer",
         "a low-priority task with no deadline when the day is full",
         "Leave it for the next day."),
    Card("priority-drop-check", "priority", "lower_priority",
         "a task that has lost its importance; maybe it is no longer needed",
         "Check whether it is still needed; if not, it can be cancelled."),
    Card("priority-weekly", "priority", "lower_priority",
         "a task not linked to this week's goals or targets",
         "Keep it for a week with more room, after this week's targets."),
    Card("priority-goal-link", "priority", "schedule",
         "a task that supports a weekly target that is behind",
         "Plan it, because it moves this week's target forward."),
    # ---- blocked: waiting on something or someone ----
    Card("blocked-move", "blocked", "move",
         "a task waiting for a reply, a delivery, a part or someone else's work",
         "Move it to after the thing it is waiting for is likely done."),
    Card("blocked-defer-check", "blocked", "defer",
         "a task that may be unblocked soon; waiting for an answer",
         "Put it on the next day and check on what it needs first."),
    Card("blocked-nudge", "blocked", "shrink",
         "a task stuck on someone else; a reply, an approval, a booking",
         "Plan a two-minute reminder message to the person it depends on."),
    Card("blocked-prepare", "blocked", "shrink",
         "a task that can be partly prepared while waiting",
         "Do the parts that don't depend on the missing piece."),
    Card("blocked-schedule-ready", "blocked", "schedule",
         "a task that was blocked but whatever it waited for has now arrived",
         "Keep it, now that what it waited for is ready."),
    Card("blocked-note", "blocked", "move",
         "a task waiting on a repair, a tradesperson, a service or an appointment",
         "Note what it is waiting for, and move it to the expected date."),
    # ---- any reason ----
    Card("any-schedule", "any", "schedule",
         "a task that was never deferred and fits in the day",
         "Plan it as it is."),
    Card("any-split-big", "any", "split",
         "any task of an hour or more on a crowded day",
         "If it is big, split it across two days."),
    Card("any-defer-full", "any", "defer",
         "any task on a day that is already full",
         "If the day is full, put it on the next day."),
    Card("any-ask-user", "any", "shrink",
         "a task deferred several times for different reasons",
         "Ask which would help most: split, shrink, move, or lower its priority."),
    Card("any-pair-habit", "any", "schedule",
         "a habit or routine task like exercise, practice or reading",
         "Pair it with something you already do every day."),
    Card("any-reward", "any", "schedule",
         "a boring chore like cleaning, paperwork or tidying",
         "Do it before something you enjoy, as a natural break."),
)

BY_ID = {c.intervention_id: c for c in CARDS}
REASONS = ("time", "unclear", "conflict", "priority", "blocked")
