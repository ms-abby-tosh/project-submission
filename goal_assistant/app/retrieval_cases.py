"""Labelled sets for the retrieval evaluation (Checkpoint 3.1 and its feedback).

Written BEFORE the first evaluation run, by reading each card's text and
asking "would this be a suitable suggestion for this person?". Several cards
can be suitable. All synthetic.
"""

# 3.1: "a suitable strategy appears in the top 3 for at least 80% of 30 synthetic
# deferral scenarios". (task title, deferral pattern, suitable intervention_ids)
STRATEGY_CASES: list[tuple[str, str, set[str]]] = [
    ("Write cover letter", "time", {"time-draft-first", "time-split", "time-estimate-real",
                                    "time-shrink"}),
    ("Write quarterly report", "time", {"time-split", "time-draft-first", "time-lighter-day",
                                        "time-morning"}),
    ("Read two chapters for class", "time", {"time-timebox", "time-split", "time-shrink"}),
    ("Pay bills and reply to emails", "time", {"time-batch", "time-shrink"}),
    ("Deep clean the kitchen", "time", {"time-split", "time-shrink", "time-timebox",
                                        "time-lighter-day"}),
    ("Finish the grant application", "time", {"time-draft-first", "time-split",
                                              "time-lighter-day", "time-morning"}),
    ("Research holiday options", "time", {"time-timebox", "time-shrink"}),
    ("Prepare slides for Monday", "unclear", {"unclear-outline", "unclear-first-step",
                                              "unclear-list-steps"}),
    ("Plan the house move", "unclear", {"unclear-split-plan", "unclear-list-steps",
                                        "unclear-first-step"}),
    ("Fill in the visa form", "unclear", {"unclear-example", "unclear-first-step",
                                          "unclear-ask"}),
    ("Clear out the garage", "unclear", {"unclear-list-steps", "unclear-first-step"}),
    ("Start learning guitar", "unclear", {"unclear-define-done", "unclear-first-step",
                                          "unclear-pair"}),
    ("Write the project proposal", "unclear", {"unclear-outline", "unclear-split-plan",
                                               "unclear-first-step"}),
    ("Fix the leaking tap", "unclear", {"unclear-pair", "unclear-ask", "unclear-example",
                                        "unclear-first-step"}),
    ("Gym session", "conflict", {"conflict-fixed-slot", "conflict-move",
                                 "conflict-other-time", "conflict-shorter"}),
    ("Spanish lesson", "conflict", {"conflict-fixed-slot", "conflict-move",
                                    "conflict-other-time"}),
    ("Dinner with parents", "conflict", {"conflict-swap", "conflict-move", "conflict-defer"}),
    ("Visit the bank", "conflict", {"conflict-move", "conflict-other-time", "conflict-defer"}),
    ("Run 5K", "conflict", {"conflict-fixed-slot", "conflict-other-time", "conflict-shorter",
                            "conflict-move"}),
    ("Repaint the fence", "priority", {"priority-quiet-day", "priority-lower",
                                       "priority-weekly", "priority-defer"}),
    ("Sort old photos", "priority", {"priority-lower", "priority-quiet-day",
                                     "priority-drop-check", "priority-weekly"}),
    ("Update personal website", "priority", {"priority-lower", "priority-weekly",
                                             "priority-quiet-day", "priority-drop-check"}),
    ("Practice interview questions", "priority", {"priority-goal-link"}),
    ("Organise the bookshelf", "priority", {"priority-lower", "priority-defer",
                                            "priority-quiet-day", "priority-drop-check"}),
    ("Call the plumber back", "blocked", {"blocked-nudge", "blocked-note", "blocked-move",
                                          "blocked-defer-check"}),
    ("Assemble the new desk", "blocked", {"blocked-move", "blocked-note",
                                          "blocked-schedule-ready"}),
    ("Submit expense claim", "blocked", {"blocked-nudge", "blocked-prepare",
                                         "blocked-defer-check"}),
    ("Finish group assignment", "blocked", {"blocked-nudge", "blocked-prepare",
                                            "blocked-defer-check"}),
    ("Book car service", "blocked", {"blocked-note", "blocked-move", "blocked-defer-check",
                                     "blocked-nudge"}),
    ("Tax return", "mixed", {"any-ask-user", "unclear-example", "time-split",
                             "any-split-big"}),
]

# History similarity: one synthetic user's completed tasks (title, actual minutes),
# and new task titles labelled with the past titles that are the SAME KIND of
# activity (good enough to estimate the new task's duration from).
HISTORY = [
    ("Write cover letter", 75), ("Write cover letter", 80), ("Write cover letter", 70),
    ("Write motivation letter", 85), ("Morning run", 35), ("Morning run", 32),
    ("Evening run", 40), ("5K run", 30), ("Weekly grocery shop", 50),
    ("Grocery shopping", 45), ("Clean the bathroom", 40), ("Clean the kitchen", 55),
    ("Vacuum the house", 30), ("Spanish lesson", 25), ("Spanish homework", 30),
    ("French lesson", 25), ("Call mum", 20), ("Call the bank", 15),
    ("Read a chapter", 35), ("Read article on budgeting", 20), ("Meal prep for the week", 90),
    ("Cook dinner", 45), ("Update CV", 60), ("Pay electricity bill", 10),
]

# (new task title, past titles that are similar enough)
HISTORY_CASES: list[tuple[str, set[str]]] = [
    ("Write cover letter", {"Write cover letter", "Write motivation letter"}),
    ("Write application letter", {"Write cover letter", "Write motivation letter"}),
    ("Draft cover letter for Acme", {"Write cover letter", "Write motivation letter"}),
    ("Morning jog", {"Morning run", "Evening run", "5K run"}),
    ("10K run", {"Morning run", "Evening run", "5K run"}),
    ("Go for a run", {"Morning run", "Evening run", "5K run"}),
    ("Buy groceries", {"Weekly grocery shop", "Grocery shopping"}),
    ("Supermarket shop", {"Weekly grocery shop", "Grocery shopping"}),
    ("Clean the living room", {"Clean the bathroom", "Clean the kitchen", "Vacuum the house"}),
    ("Mop the floors", {"Clean the bathroom", "Clean the kitchen", "Vacuum the house"}),
    ("Tidy the house", {"Clean the bathroom", "Clean the kitchen", "Vacuum the house"}),
    ("Spanish practice", {"Spanish lesson", "Spanish homework", "French lesson"}),
    ("Italian lesson", {"Spanish lesson", "French lesson"}),
    ("Learn Spanish vocabulary", {"Spanish lesson", "Spanish homework"}),
    ("Call dad", {"Call mum"}),
    ("Phone the insurance company", {"Call the bank"}),
    ("Call grandma", {"Call mum"}),
    ("Read a book chapter", {"Read a chapter"}),
    ("Read news article", {"Read article on budgeting"}),
    ("Batch cook lunches", {"Meal prep for the week", "Cook dinner"}),
    ("Make dinner", {"Cook dinner"}),
    ("Update resume", {"Update CV"}),
    ("Refresh LinkedIn profile", {"Update CV"}),
    ("Pay water bill", {"Pay electricity bill"}),
    ("Pay phone bill", {"Pay electricity bill"}),
    ("Fix the bike", set()),                     # nothing similar: should find none
    ("Book dentist appointment", set()),
    ("Plant tomatoes", set()),
    ("Assemble bookshelf", set()),
    ("Prepare tax documents", set()),
]

# Synthetic users for the estimate check (3.1: "after two weeks, retrieval-based
# estimates average within 25% of actual time, compared against the user's own
# estimates"). Each kind of task has a true typical duration; the user's own
# estimates are optimistic (the usual planning fallacy), by the given factor.
ESTIMATE_USERS = [
    {"name": "EstA", "optimism": 0.6, "kinds": {
        "letter": (["Write cover letter", "Write motivation letter", "Write application letter"], 75),
        "run": (["Morning run", "Evening run", "Go for a run"], 35),
        "clean": (["Clean the kitchen", "Clean the bathroom", "Tidy the house"], 45)}},
    {"name": "EstB", "optimism": 0.7, "kinds": {
        "study": (["Spanish lesson", "Spanish homework", "Spanish practice"], 30),
        "shop": (["Weekly grocery shop", "Grocery shopping", "Buy groceries"], 50),
        "cook": (["Cook dinner", "Make dinner", "Meal prep"], 60)}},
    {"name": "EstC", "optimism": 0.5, "kinds": {
        "report": (["Write report", "Write weekly report", "Draft report"], 90),
        "call": (["Call mum", "Call dad", "Call grandma"], 20),
        "read": (["Read a chapter", "Read a book chapter", "Read two chapters"], 40)}},
]
