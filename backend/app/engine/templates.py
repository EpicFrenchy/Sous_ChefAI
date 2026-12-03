"""Deterministic speech templates. The ONLY place spoken text is produced (design decision 5)."""

from __future__ import annotations

import math
from fractions import Fraction

from app.domain.conditions import MixingDone, TimerElapsed, iter_leaves
from app.domain.recipe import Ingredient, Recipe, Step

WRONG_CONTAINER = "That looks like {detected}, I need {expected}."
POUR = "Got the {ingredient}. Start pouring."
CUES = ("Almost there.", "Slowly now, just a little more.")
STOP = "Stop. That's {grams} grams."
STOP_WHILE_HELD = "Stop, that's enough. I'll wait until you say continue."
OVERSHOOT = (
    "That's about {over} grams over: {grams} instead of {target}. "
    "Say close enough to carry on, or spoon a little out and I'll tell you when it's right."
)
REMOVE_SOME = "Okay. Take a little out and I'll tell you when it's right."
BACK_IN_RANGE = "That's right now."
CLOSE_ENOUGH = "Okay, close enough."
WEIGHT_CONFIRMED_BY_USER = "Okay, I'll take your word for it."
FALLBACK_VOICE = "I can't weigh this one because {reason}, so just say done when it's in."
REASON_NO_DENSITY = "I don't have a reliable weight for {ingredient}"
REASON_TINY = "{grams} grams is below what the scale can measure reliably"
REASON_NO_SCALE = "the scale isn't connected"
BOWL_LIFTED = "The bowl is off the scale. Put it back and I'll pick up where we left off."
BOWL_REPLACED = "Got it, {grams} grams so far. Keep going."
SCALE_LOST = "I've lost the scale. Check its connection, or say done once the {ingredient} is in."
SCALE_LOST_NOTE = "I've lost the scale connection. I'll ask you to confirm amounts until it's back."
SCALE_BACK = "The scale is back."
SCALE_LOST_PAUSED = (
    "I've lost the scale, so I've paused this step. Check its cable. If the {ingredient} is all "
    "in, say continue and I'll take your word for it."
)
SCALE_BACK_PAUSED = "The scale is back. Say continue to carry on."
CAMERA_LOST_CONTAINER = (
    "The camera isn't sending video, so I can't check the {ingredient} tag yet. I'll wait."
)
#: Identity of a loose ingredient comes only from its tag, or from the user explicitly.
NEED_CONTAINER = "Show the {ingredient} container's tag to the camera first."
NEED_CONTAINER_MANUAL = (
    "Show the {ingredient} tag to the camera, or say this is {ingredient} to confirm it yourself."
)
NO_TAG = (
    "The {ingredient} has no tag yet. Say this is {ingredient} when you're holding it, "
    "or assign a tag in Settings, Containers."
)
MANUAL_OFFER = (
    "The camera still isn't sending video. Say this is {ingredient}, or press confirm, to carry on."
)
MANUAL_CONFIRMED = "Okay, {ingredient}, confirmed by you. Start pouring."
MANUAL_NOT_ALLOWED = "I can only tell the {ingredient} by its tag. Show the tag to the camera."
#: The mixing detector is a heuristic: it suggests, the user decides.
MIX_SUGGEST = "This looks mixed. Say done when you're happy."
# The current step's own timer ("beat for 3 minutes"), controlled by voice or the buttons.
TIMER_READY = "Say start when you begin."
#: A background (bake) timer: asked for when the tray is in, alerts when it is time to take it out.
BAKE_READY = "Put the tray in the oven. Say start when it is in."
BAKE_UP = "The bake time is up. Take the tray out. Say done when it is out."
TIMER_STARTED = "Timer started, {left}."
TIMER_WAITING = "Okay, waiting until you resume."
TIMER_RESUMING = "Resuming, {left} left."
TIMER_NOTHING_RUNNING = "Nothing is running."
TIMER_ALREADY_RUNNING = "Already running."
TIMER_NOTHING_PAUSED = "Nothing is paused."
TIMER_NOT_STARTED = "The timer hasn't started. Say start when you begin, it's {left}."
TIMES_UP = "Time's up."
#: The low end of a range timer ("bake 9 to 11 minutes").
RANGE_CHECK = "It has been {elapsed}. Check if it is {cue}. I will check again in {gap}."
#: "How much time is left?" (``handlers/timers.time_left``). One timer:
TIME_LEFT_RUNNING = "About {left} left on {name}."
TIME_LEFT_PAUSED = "{Name} is paused with {left} left."
TIME_LEFT_NOT_STARTED = "The {name} timer has not started. It is {left}. Say start when you begin."
#: Several timers, one short clause each ("Baking has 6 minutes 20 seconds left. ...").
TIME_LEFT_MANY_RUNNING = "{Name} has {left} left."
TIME_LEFT_MANY_PAUSED = "{Name} is paused with {left} left."
TIME_LEFT_MANY_NOT_STARTED = "{Name} has not started."
NO_TIMERS = "There is no timer right now."
#: "done" while the step's timer still has more than 20 % to go: asked once.
DONE_EARLY_CONFIRM = "There are still {left} left. Say done again to move on, or keep going."
TIMER_FIRED = "{label} timer is done!"
TIMER_REMINDER = "Back to step {order}. {instruction}"
TIMER_SET = "Timer set for {left}."
TIMER_CANCELLED = "{label} timer cancelled."
NO_TIMER_TO_CANCEL = "There's no timer to cancel."
PAUSED = "Paused. Timers keep running. Say resume when you're ready."
HELD = "Okay, I'll wait. Say continue when you're ready."
RESUMED = "Okay, let's go on."
SKIPPING = "Skipping this step."
FIRST_STEP = "We're already on the first step."
BACK_ALREADY_ADDED = (
    "You've already added the {ingredient}, and I can't take it back out of the bowl. "
    "Say continue to move on."
)
STATUS = "We're on step {order}. {instruction}"
UNKNOWN = "Sorry, I didn't catch that. You can say repeat, skip, back, pause, or time left."
OVERRIDE_MISMATCH = "Okay, that's {claimed}. This step needs the {expected}."
FINISHED = "That's the last step. Enjoy your {title}!"
FINISHED_WAITING = "That's the last step. I'll let you know when the {labels} timer is done."
SESSION_ENDED = "Session ended. Happy cooking!"
NEXT_PREVIEW = "After this: {instruction}"
NEXT_LAST = "This is the last step."
HOW_MUCH = "You need {amount} of {ingredient}."
HOW_MUCH_GRAMS = "You need {grams} grams of {ingredient}, that's {amount}."
HOW_MUCH_POURING = " So far you have {poured} of {target} grams."
HOW_MUCH_NONE = "This step doesn't need a measured ingredient."
NO_QA = "I can't answer cooking questions yet. Let's keep going with the recipe."
CONFIRM = {
    "skip": "Did you want to skip this step? Say yes or no.",
    "back": "Did you want to go back a step? Say yes or no.",
    "stop_session": "Did you want to end the session? Say yes or no.",
}
CONFIRM_CANCELLED = "Okay, carrying on."
NOTHING_TO_CONFIRM = "Okay."
SLOWER = "Okay, I'll speak more slowly."
FASTER = "Okay, I'll speak a bit faster."
LOUDER = "Okay, louder."
QUIETER = "Okay, quieter."


#: Phrase variants, picked by a per-key rotating counter in engine state (deterministic).
#: Every variant keeps the key phrase ("Stop.", "Pour it into the bowl", "well mixed") so the
#: meaning is constant and only the wording around it varies. Index 0 is used first.
VARIANTS: dict[str, tuple[str, ...]] = {
    "pour": (
        POUR,
        "There's the {ingredient}. Start pouring.",
        "Got it, the {ingredient}. Start pouring.",
    ),
    "stop": (STOP, "Stop. {grams} grams, perfect.", "Stop. That's {grams} grams, right on."),
    "cue0": (CUES[0], "Nearly there.", "Getting close."),
    "cue1": (CUES[1], "Just a touch more.", "Slowly, nearly done."),
    "mix_suggest": (
        MIX_SUGGEST,
        "Looks mixed to me. Say done when you're happy.",
        "That looks well mixed. Say done when you're happy.",
    ),
    "skip": (SKIPPING, "Okay, skipping it.", "Skipping ahead."),
    "resumed": (RESUMED, "Alright, back to it.", "Okay, on we go."),
    "finished": (
        FINISHED,
        "And that's the last step. Enjoy your {title}!",
        "All done. Enjoy your {title}!",
    ),
}

#: Terse verbosity replacements (one short action per utterance).
TERSE: dict[str, str] = {
    "pour": "{ingredient}: pour it into the bowl.",
    "stop": "Stop.",
    "mix_suggest": "Looks mixed. Say done if so.",
    "skip": "Skipping.",
}

SAY_DIFFERENTLY = "In other words: {instruction}"


def first_sentence(text: str) -> str:
    """The first sentence of ``text`` (for terse verbosity)."""
    for i, ch in enumerate(text):
        if ch in ".!?" and (i + 1 == len(text) or text[i + 1] == " "):
            return text[: i + 1]
    return text


def fmt_grams(g: float) -> str:
    """Speakable grams: whole numbers above 10, one decimal below."""
    if g >= 10:
        return str(round(g))
    r = round(g, 1)
    return str(int(r)) if r == int(r) else str(r)


def fmt_duration(seconds: float) -> str:
    """Speakable duration, e.g. "4 minutes 30 seconds"."""
    s = max(0, math.ceil(seconds - 1e-9))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h} hour{'s' if h != 1 else ''}")
    if m:
        parts.append(f"{m} minute{'s' if m != 1 else ''}")
    if sec or not parts:
        parts.append(f"{sec} second{'s' if sec != 1 else ''}")
    return " ".join(parts)


def fmt_about(seconds: float) -> str:
    """A rounded duration for "about ... left": whole minutes from 2 minutes up, else to the
    next 10 seconds above a minute and the next 5 seconds below ("About 3 minutes")."""
    s = max(0.0, seconds)
    if s >= 120:
        return fmt_duration(int(s / 60 + 0.5) * 60)
    step = 10 if s >= 60 else 5
    return fmt_duration(math.ceil(s / step - 1e-9) * step)


def fmt_range(low: float, high: float) -> str:
    """A duration range: "9 to 11 minutes" (whole minutes), else "90 seconds to 2 minutes"."""
    lo, hi = round(low), round(high)
    if lo % 60 == 0 and hi % 60 == 0 and hi < 3600:
        return f"{lo // 60} to {hi // 60} minutes"
    return f"{fmt_duration(lo)} to {fmt_duration(hi)}"


def fmt_quantity(q: float | None) -> str:
    """Speakable quantity: 1.5 -> "1 1/2"."""
    if q is None:
        return ""
    f = Fraction(q).limit_denominator(8)
    whole, rem = divmod(f.numerator, f.denominator)
    if rem == 0:
        return str(whole)
    frac = f"{rem}/{f.denominator}"
    return f"{whole} {frac}" if whole else frac


class _SafeMap(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render_step(
    step: Step,
    ingredient: Ingredient | None,
    target_grams: float | None,
    verbosity: str = "normal",
) -> str:
    """Fill the step's spoken template from its first ingredient, at a verbosity level.

    terse: first sentence only. detailed: adds the volume measure and ingredient notes.
    """
    text = render_template(step.spoken_text, ingredient, target_grams)
    if verbosity == "terse":
        return first_sentence(text)
    if verbosity == "detailed" and ingredient is not None:
        extra = []
        if ingredient.quantity and ingredient.unit and target_grams is not None:
            extra.append(f"That's about {fmt_quantity(ingredient.quantity)} {ingredient.unit}.")
        if ingredient.notes:
            extra.append(ingredient.notes)
        text = " ".join([text, *extra])
    return text


#: Weighed ingredients are announced from one fixed template (never an LLM):
#: "Pour the sugar. Half a cup, about 100 grams."
ADD_INGREDIENT = "Pour the {ingredient}. {amount}, about {grams} grams."
ADD_INGREDIENT_GRAMS = "Pour the {ingredient}. {grams} grams."
ADD_INGREDIENT_TERSE = "Pour the {ingredient}, {grams} grams."
BOWL_FIRST = "Put the bowl on the scale."

_FRACTIONS = {
    0.25: ("A quarter", "a quarter"),
    0.33: ("A third of a", "a third of a"),
    0.5: ("Half a", "half a"),
    0.67: ("Two thirds of a", "two thirds of a"),
    0.75: ("Three quarters of a", "three quarters of a"),
}
_NUMBERS = ["Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]
_UNITS = {
    "cup": ("cup", "cups"), "cups": ("cup", "cups"), "c": ("cup", "cups"),
    "tbsp": ("tablespoon", "tablespoons"), "tablespoon": ("tablespoon", "tablespoons"),
    "tablespoons": ("tablespoon", "tablespoons"), "tsp": ("teaspoon", "teaspoons"),
    "teaspoon": ("teaspoon", "teaspoons"), "teaspoons": ("teaspoon", "teaspoons"),
    "ml": ("millilitre", "millilitres"), "l": ("litre", "litres"),
    "oz": ("ounce", "ounces"), "stick": ("stick", "sticks"), "sticks": ("stick", "sticks"),
}  # fmt: skip


def amount_phrase(quantity: float | None, unit: str | None) -> str | None:
    """A kitchen measure in words: (0.5, "cup") -> "Half a cup", (2, "tbsp") -> "Two
    tablespoons", (1.5, "cups") -> "One and a half cups". None for grams, counts or unknown
    units (the grams are said anyway)."""
    if not quantity or quantity <= 0 or not unit:
        return None
    names = _UNITS.get(unit.strip().lower().rstrip("."))
    if names is None:
        return None
    one, many = names
    whole = int(quantity)
    frac = round(quantity - whole, 2)
    frac_key = min(_FRACTIONS, key=lambda f: abs(f - frac)) if frac > 0.1 else None
    if frac_key is not None and abs(frac_key - frac) > 0.05:
        return None  # an odd amount: grams only
    if whole == 0 and frac_key is not None:
        # "Half a cup", "A quarter teaspoon", "Three quarters of a cup"
        return f"{_FRACTIONS[frac_key][0]} {one}"
    if whole > 10:
        return None
    word = _NUMBERS[whole]
    if frac_key is None:
        return f"{word} {one if whole == 1 else many}"
    frac_word = {0.5: "a half", 0.25: "a quarter", 0.75: "three quarters", 0.33: "a third",
                 0.67: "two thirds"}[frac_key]  # fmt: skip
    return f"{word} and {frac_word} {many}"


def render_add(
    ingredient: Ingredient, grams: float, verbosity: str = "normal", first: bool = False
) -> str:
    """The announcement for a weighed ingredient (deterministic)."""
    g = fmt_grams(grams)
    if verbosity == "terse":
        text = ADD_INGREDIENT_TERSE.format(ingredient=ingredient.name, grams=g)
    else:
        amount = amount_phrase(ingredient.quantity, ingredient.unit)
        text = (
            ADD_INGREDIENT.format(ingredient=ingredient.name, amount=amount, grams=g)
            if amount
            else ADD_INGREDIENT_GRAMS.format(ingredient=ingredient.name, grams=g)
        )
        if verbosity == "detailed" and ingredient.notes:
            text = f"{text} {ingredient.notes}"
    return f"{BOWL_FIRST} {text}" if first else text


def render_template(
    template: str, ingredient: Ingredient | None, target_grams: float | None
) -> str:
    """Fill ``{ingredient}``, ``{grams}``, ``{quantity}``, ``{unit}`` placeholders."""
    values = _SafeMap()
    if ingredient is not None:
        values["ingredient"] = ingredient.name
        values["quantity"] = fmt_quantity(ingredient.quantity)
        values["unit"] = ingredient.unit or ""
        grams = target_grams if target_grams is not None else ingredient.grams
        if grams is not None:
            values["grams"] = fmt_grams(grams)
    return template.format_map(values)


# "What is this?" answers (spoken via QuestionAnswered; the label comes from the container
# registry, the packaged-item detector, or a short LLM noun phrase).
WHAT_IS_THIS_MARKER = "That's the {label} container."
WHAT_IS_THIS_PACKAGED = "That looks like {label}."
WHAT_IS_THIS_GUESS = "I think that's {label}, but I can't be sure."
WHAT_IS_THIS_UNKNOWN = (
    "I can't tell what that is. Hold it up closer to the camera, or just tell me what it is."
)

# Mixing when the camera can't judge it (MixingInconclusive).
MIX_TIME_CUE_NOW = "I can't judge the mix from the camera. Say done when it looks smooth."


# --- the recipe read-out (before step 1, and "what is the plan") ------------------------------
PLAN_INTRO = "Here is the plan for {title}: {steps} steps, about {time} in all."
PLAN_INTRO_NO_TIME = "Here is the plan for {title}: {steps} steps."
PLAN_END = "Say start when you are ready, or say read it again."
PLAN_ASK = "Do you want me to read the recipe first? Say yes or no."
PLAN_CONNECTORS = ("First", "Then", "After that", "Next")
PLAN_LAST = "Finally"
#: Spoken words per second at normal speed (about 150 words a minute): the read-out's estimate.
WORDS_PER_S = 2.5
#: The read-out should take about this long at most; longer recipes are grouped harder.
PLAN_BUDGET_S = 75.0


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _clause(step: Step, short: bool) -> str:
    """One step as a lower-case clause, with its time if the text doesn't say it."""
    text = " ".join(step.instruction_text.split()).rstrip(".!;:, ")
    if short:
        for cut in ("; ", ", "):
            head = text.split(cut, 1)[0]
            if len(head.split()) >= 3:
                text = head
    if text[:2] != text[:2].upper() or len(text) < 2:
        text = text[:1].lower() + text[1:]
    if not any(ch.isdigit() for ch in text):
        for leaf in iter_leaves(step.completion):
            if isinstance(leaf, TimerElapsed):
                text += f" for {fmt_duration(leaf.seconds)}"
                break
            if isinstance(leaf, MixingDone) and leaf.min_seconds >= 60:
                text += f" for about {fmt_duration(round(leaf.min_seconds / 60) * 60)}"
                break
    return text


def _phrases(recipe: Recipe, short: bool) -> list[str]:
    """Consecutive weighed additions are one phrase ("add the butter, sugar and brown sugar");
    every other step is its own phrase. Each step appears once."""
    names = {i.id: i.name.lower() for i in recipe.ingredients}
    out: list[str] = []
    adds: list[str] = []
    for step in recipe.steps:
        refs = [names[r] for r in step.ingredient_refs if r in names]
        if step.action_type.value == "add" and refs:
            adds.extend(n for n in refs if n not in adds)
            continue
        if adds:
            out.append(f"add the {_join(adds)}")
            adds = []
        out.append(_clause(step, short))
    if adds:
        out.append(f"add the {_join(adds)}")
    return [p for p in out if p.strip()]


def _sentences(phrases: list[str], per_sentence: int) -> list[str]:
    groups = [phrases[i : i + per_sentence] for i in range(0, len(phrases), per_sentence)]
    out = []
    for k, g in enumerate(groups):
        if k == 0:
            conn = PLAN_CONNECTORS[0]  # "First"
        elif k == len(groups) - 1:
            conn = PLAN_LAST  # "Finally"
        else:
            # Then, After that, Next, Then, ...
            conn = PLAN_CONNECTORS[1 + (k - 1) % (len(PLAN_CONNECTORS) - 1)]
        out.append(f"{conn}, {_join(g)}.")
    return out


def plan_seconds(text: str, rate: float = 1.0) -> float:
    """Estimated speaking time of ``text`` at ``rate`` (1 = normal)."""
    return len(text.split()) / (WORDS_PER_S * max(0.1, rate))


def render_plan(recipe: Recipe, ending: bool = True, rate: float = 1.0) -> str:
    """The recipe read-out, from the recipe data only (deterministic; no LLM).

    "Here is the plan for X: 18 steps, about 45 minutes in all. First, preheat the oven to
    375°F. Then, add the butter, granulated sugar and brown sugar. After that, beat butter and
    sugars until creamy... Finally, move to wire racks to cool completely. Say start when you
    are ready, or say read it again." Steps are grouped harder (shorter clauses, two per
    sentence) until it fits ``PLAN_BUDGET_S`` at the speaking ``rate``."""
    if recipe.total_time_minutes:
        intro = PLAN_INTRO.format(
            title=recipe.title,
            steps=len(recipe.steps),
            time=fmt_duration(round(recipe.total_time_minutes) * 60),
        )
    else:
        intro = PLAN_INTRO_NO_TIME.format(title=recipe.title, steps=len(recipe.steps))
    text = ""
    for short, per in ((False, 1), (True, 1), (True, 2), (True, 3)):
        body = " ".join(_sentences(_phrases(recipe, short), per))
        text = " ".join(p for p in (intro, body, PLAN_END if ending else "") if p)
        if plan_seconds(text, rate) <= PLAN_BUDGET_S:
            break
    return text
