"""Information requests and speech adjustments. None of these change session state."""

from __future__ import annotations

from app.domain.actions import AdjustSpeech, SpeechPriority
from app.domain.events import Intent, QuestionAnswered
from app.domain.recipe import Ingredient
from app.engine import templates as T
from app.engine.flow import current_plan
from app.engine.state import Status, WeightPhase
from app.engine.txn import Txn

P = SpeechPriority


def whats_next(tx: Txn) -> None:
    """Preview the next step without moving."""
    s = tx.state
    if s.status is not Status.RUNNING or s.is_last_step:
        tx.say(T.NEXT_LAST, P.CUE, "whats_next")
        return
    nxt = s.recipe.steps[s.step_index + 1]
    tx.say(T.NEXT_PREVIEW.format(instruction=nxt.instruction_text), P.CUE, "whats_next")


def _find_ingredient(tx: Txn, slot: str | None) -> Ingredient | None:
    s = tx.state
    if slot:
        key = slot.lower().strip()
        for ing in s.recipe.ingredients:
            if key in ing.name.lower() or ing.name.lower() in key:
                return ing
    if s.status is Status.RUNNING:
        return current_plan(s).ingredient
    return None


def how_much(tx: Txn, slot: str | None) -> None:
    """Answer a quantity question for the named or current ingredient."""
    s = tx.state
    ing = _find_ingredient(tx, slot)
    if ing is None:
        tx.say(T.HOW_MUCH_NONE, P.CUE, "how_much")
        return
    amount = f"{T.fmt_quantity(ing.quantity)} {ing.unit or ''}".strip() if ing.quantity else ""
    plan = current_plan(s) if s.status is Status.RUNNING else None
    on_step = plan is not None and plan.ingredient is not None and plan.ingredient.id == ing.id
    grams = (plan.weight_target if on_step and plan and plan.weight_target else None) or ing.grams
    if grams is not None and amount:
        text = T.HOW_MUCH_GRAMS.format(grams=T.fmt_grams(grams), ingredient=ing.name, amount=amount)
    elif grams is not None:
        text = (
            T.HOW_MUCH_GRAMS.split(",")[0].format(grams=T.fmt_grams(grams), ingredient=ing.name)
            + "."
        )
    else:
        text = T.HOW_MUCH.format(amount=amount or "some", ingredient=ing.name)
    if (
        on_step
        and plan
        and plan.weight_target
        and s.weight_phase in (WeightPhase.POURING, WeightPhase.OVERSHOOT)
    ):
        text += T.HOW_MUCH_POURING.format(
            poured=T.fmt_grams(s.poured_g), target=T.fmt_grams(plan.weight_target)
        )
    tx.say(text, P.CUE, "how_much")


def no_qa(tx: Txn) -> None:
    """A cooking question with no answering service available."""
    tx.say(T.NO_QA, P.CUE, "no_qa")


def on_question_answered(tx: Txn, ev: QuestionAnswered) -> None:
    """Speak an edge-provided answer. Never changes session state."""
    tx.note("question_answered", "Cooking question answered", question=ev.question)
    tx.say(ev.answer, P.CUE, "answer", remember=False)


_ADJUST = {
    Intent.SPEAK_SLOWER: (AdjustSpeech(rate_step=-1), T.SLOWER),
    Intent.SPEAK_FASTER: (AdjustSpeech(rate_step=1), T.FASTER),
    Intent.LOUDER: (AdjustSpeech(volume_step=1), T.LOUDER),
    Intent.QUIETER: (AdjustSpeech(volume_step=-1), T.QUIETER),
}


def adjust_speech(tx: Txn, intent: Intent) -> None:
    """Rate / volume change, applied by the speech queue at the edge."""
    action, ack = _ADJUST[intent]
    tx.emit(action)
    tx.say(ack, P.CUE, "adjust_speech", remember=False)
