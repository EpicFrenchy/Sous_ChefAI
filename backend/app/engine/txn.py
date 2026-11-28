"""A small builder used inside one ``step()`` call to accumulate state updates and actions.

It mutates only itself (a local object); the engine as a whole stays a pure function.
"""

from __future__ import annotations

from typing import Any

from app.domain.actions import Action, LogNote, Speak, SpeechPriority
from app.engine.state import EngineState


class Txn:
    """Accumulates the result of handling one event."""

    def __init__(self, state: EngineState, now: float) -> None:
        self.state = state
        self.now = now
        self.actions: list[Action] = []

    def set(self, **updates: Any) -> None:
        """Replace fields on the state."""
        self.state = self.state.model_copy(update=updates)

    def emit(self, *actions: Action) -> None:
        """Append actions."""
        self.actions.extend(actions)

    def say(self, text: str, priority: SpeechPriority, key: str, remember: bool = True) -> None:
        """Speak; INSTRUCTION speech is remembered for "repeat" unless ``remember`` is False."""
        self.actions.append(Speak(text=text, priority=priority, key=key))
        if remember and priority is SpeechPriority.INSTRUCTION:
            self.set(last_instruction=text)

    def pick(self, key: str, **fmt: str) -> str:
        """A phrase for template ``key``: terse form, or the next variant in rotation."""
        from app.engine import templates as T

        cfg = self.state.config
        if cfg.verbosity == "terse" and key in T.TERSE:
            return T.TERSE[key].format(**fmt)
        options = T.VARIANTS[key]
        n = self.state.phrase_counts.get(key, 0)
        text = options[n % len(options)] if cfg.phrase_variation else options[0]
        self.set(phrase_counts={**self.state.phrase_counts, key: n + 1})
        return text.format(**fmt)

    def note(self, code: str, message: str, **data: str | float | int | bool | None) -> None:
        """Add a LogNote."""
        self.actions.append(LogNote(code=code, message=message, data=dict(data)))

    def result(self) -> tuple[EngineState, list[Action]]:
        """Final (state, actions)."""
        return self.state, self.actions
