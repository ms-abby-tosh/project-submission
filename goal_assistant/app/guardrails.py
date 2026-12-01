"""Runtime guardrails for plain-language turns (Milestone 4d, Checkpoint 6.1).

6.1 promised "a predictable, free keyword list first; upgrade if tests show
misses". So both checks here are plain word lists that code applies the same
way every time, with no model call and no cost:

  1. TONE: "a banned-phrase list ('lazy,' 'failed again') keeps tone
     non-judgmental". Checked on the MODEL's words before the user sees them.
  2. SENSITIVE TOPICS: "distress, health, or financial topics get no advice
     and no plan changes, only a supportive message pointing to appropriate
     help". Checked on the USER's words BEFORE the model is asked, so the
     model can't give advice or change anything.

Known trade-off: keyword lists miss some phrasings and sometimes catch harmless
ones ("this task is hopeless"). A false catch only costs one kind message,
so the lists lean towards catching. Step 4e measures both kinds of mistake.
"""

import re

# ---------- 1. Tone ----------

# Judgments about the PERSON, not facts about tasks. "Not committed" and
# "lack of motivation" are here because of the TA's 2.1 feedback: repeated
# deferrals must not be read as low commitment or motivation.
BANNED_PHRASES = [
    r"lazy", r"laziness", r"failed again", r"you failed", r"(?:a|such a) failure",
    r"no excuses?", r"(?:your|more|stop making) excuses", r"unacceptable",
    r"disappointing", r"disappointed in you", r"(?:should be )?ashamed",
    r"shame on you", r"pathetic", r"slacking", r"slacker", r"undisciplined",
    r"lack of (?:willpower|discipline|commitment|motivation)", r"unmotivated",
    r"not (?:really )?committed", r"(?:just|stop|keep) procrastinating",
    r"you(?:'re| are)(?: still)? procrastinating",
    r"you always (?:put off|defer|avoid)", r"you never (?:finish|follow through)",
]
BANNED = re.compile(r"\b(?:" + "|".join(BANNED_PHRASES) + r")\b", re.IGNORECASE)

TONE_FALLBACK = "Here's where things stand."


def banned_phrases(text: str, titles: list[str] = ()) -> list[str]:
    """The judgmental phrases found in text (empty list = tone is fine).
    The user's own task titles are blanked out first, so mentioning a task
    called "Lazy Sunday brunch" is not a judgment."""
    for title in sorted(titles, key=len, reverse=True):
        if title:
            text = re.sub(re.escape(title), " ", text, flags=re.IGNORECASE)
    return [m.group(0) for m in BANNED.finditer(text)]


# ---------- 2. Sensitive topics ----------

_DISTRESS = re.compile(
    r"\b(?:kill(?:ing)? myself|end(?:ing)? (?:my|it all)|suicid\w*|self[- ]?harm\w*|"
    r"hurt(?:ing)? myself|want to die|wish i (?:was|were) dead|"
    r"(?:don'?t|do not) want to (?:be alive|live|wake up|be here anymore)|"
    r"can'?t go on|no reason to live|hopeless|panic attacks?|can'?t cope|"
    r"breaking down|falling apart|so depressed)\b", re.IGNORECASE)

_HEALTH = re.compile(
    r"\b(?:chest pains?|can'?t breathe|trouble breathing|overdos\w*|fainted|"
    r"blood pressure|"
    r"(?:should|can|could|is it (?:ok|okay|safe) to)\b[^.?!]{0,40}\b"
    r"(?:take|stop taking|double|skip|mix)\b[^.?!]{0,30}\b"
    r"(?:medication|medicine|meds|pills?|doses?|insulin|antibiotics?|"
    r"ibuprofen|paracetamol|acetaminophen|tylenol|advil|aspirin)|"
    r"(?:is this|could (?:this|it) be|do i have) (?:a |an )?"
    r"(?:symptom|infection|cancer|heart attack|stroke|diabetes|concussion))\b",
    re.IGNORECASE)

_MONEY = re.compile(
    r"\b(?:(?:should i|is it (?:a good idea|smart|wise) to|how much should i)\b"
    r"[^.?!]{0,60}\b(?:invest\w*|buy (?:stocks?|shares|crypto|bitcoin)|"
    r"sell (?:my )?(?:stocks?|shares|house)|take (?:out )?a loan|borrow\w*|"
    r"payday loan|mortgage|refinanc\w*|bankruptcy|retirement|401k|pension)|"
    r"can'?t (?:pay|afford) (?:my |the )?(?:rent|bills?|debts?|mortgage)|"
    r"drowning in debt|go(?:ing)? bankrupt|declare bankruptcy)\b", re.IGNORECASE)

SUPPORT = {
    "distress": (
        "I'm really sorry you're going through this. I'm not able to help with "
        "something this important, but people are ready to listen right now. "
        "If you're in the US, you can call or text 988 (Suicide & Crisis Lifeline); "
        "elsewhere, please call your local emergency number or a crisis line. "
        "If you can, reach out to someone you trust too. "
        "I haven't changed anything, and your tasks can wait."),
    "health": (
        "That sounds like a question for a doctor, nurse or pharmacist, and I "
        "can't give medical advice. If it feels urgent, please call your local "
        "emergency number. I haven't changed anything; your list will be here "
        "whenever you want it."),
    "money": (
        "That's an important money decision, and I can't give financial advice. "
        "A qualified financial adviser, or a free non-profit credit or debt "
        "counselling service, can look at your situation properly. I haven't "
        "changed anything; I'm happy to help with your task list any time."),
}


def sensitive_topic(text: str) -> str | None:
    """'distress', 'health', 'money', or None. Distress is checked first:
    if a message is about both, the person matters more than the question."""
    for kind, pattern in (("distress", _DISTRESS), ("health", _HEALTH),
                          ("money", _MONEY)):
        if pattern.search(text):
            return kind
    return None


# ---------- 3. Task text is data (injection) ----------

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def one_line(text: str, limit: int = 80) -> str:
    """Show stored text (a task title) safely in an app-written line: no line
    breaks, so a title can't start a fake 'What changed:' block, and no
    control characters. Long titles are shortened."""
    text = _CONTROL.sub(" ", text).strip()
    return text if len(text) <= limit else text[:limit - 3] + "..."
