"""The recipe read-out before step 1 (status ``BRIEFING``).

On start with ``readout: on`` the engine reads the plan (``templates.render_plan``, built from
the recipe data only) and waits. "start", "skip", "done" or "continue" go to step 1; "read it
again" and "what is the plan" read it once more. With ``readout: ask`` it first asks whether to
read it: "yes" reads, "no" goes to step 1. Pure: no I/O.
"""

from __future__ import annotations

from app.domain.actions import SpeechPriority
from app.domain.events import Intent
from app.engine import templates as T
from app.engine.flow import enter_step
from app.engine.state import Status
from app.engine.txn import Txn

P = SpeechPriority

#: Intents that end the read-out and go to step 1.
BEGIN = frozenset(
    {Intent.START, Intent.SKIP, Intent.DONE, Intent.CONTINUE, Intent.RESUME, Intent.CLOSE_ENOUGH}
)


def open_briefing(tx: Txn, ask: bool) -> None:
    """Enter ``BRIEFING``: read the plan, or (``ask``) ask whether to read it."""
    tx.set(status=Status.BRIEFING)
    if ask:
        tx.set(briefing_asked=True)
        tx.say(T.PLAN_ASK, P.INSTRUCTION, "plan_ask")
        return
    read(tx)


def read(tx: Txn) -> None:
    """Read the plan (remembered, so "repeat" reads it again)."""
    tx.set(briefing_asked=False)
    tx.note("readout", "Recipe read out", steps=len(tx.state.recipe.steps))
    s = tx.state
    tx.say(T.render_plan(s.recipe, rate=s.config.speech_rate), P.INSTRUCTION, "plan")


def begin(tx: Txn, how: str) -> None:
    """Leave the read-out and go to step 1."""
    tx.set(status=Status.RUNNING, briefing_asked=False)
    tx.note("readout_done", "Read-out finished", how=how)
    enter_step(tx, 0)


def on_voice(tx: Txn, intent: Intent) -> bool:
    """Handle ``intent`` during the read-out. Returns True if it was consumed."""
    asked = tx.state.briefing_asked
    if intent in (Intent.READ_AGAIN, Intent.PLAN) or (asked and intent is Intent.CONFIRM_YES):
        read(tx)
        return True
    if intent in BEGIN or (asked and intent is Intent.CONFIRM_NO):
        begin(tx, "declined" if intent is Intent.CONFIRM_NO else intent.value)
        return True
    return False
