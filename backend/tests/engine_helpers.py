"""Shared fixtures for engine tests: a small recipe exercising every step kind, and a driver."""

from __future__ import annotations

from typing import Any

from app.domain.actions import Action, Speak, SpeechPriority
from app.domain.conditions import MixingDone, TimerElapsed, VoiceConfirm, WeightReached
from app.domain.events import EventBase, Intent, SessionStarted, VoiceCommand
from app.domain.recipe import ActionType, Ingredient, Recipe, Source, Step, TimerSpec
from app.engine.config import EngineConfig
from app.engine.machine import initial_state, step
from app.engine.state import EngineState, WeightPhase
from app.engine.validate import check_invariants


def make_recipe() -> Recipe:
    """Steps: 1 flour (tagged, 120 g, starts oven timer), 2 sugar (untagged, 100 g),
    3 salt (2 g: below scale resolution), 4 mystery powder (no density), 5 mix, 6 rest timer."""
    return Recipe(
        id="test_recipe",
        title="Test Cake",
        canonical_key="test_cake",
        servings=4,
        source=Source(file_name="engine_helpers.py", attribution="tests"),
        ingredients=[
            Ingredient(
                id="flour", name="flour", quantity=1, unit="cup", grams=120, container_tag_id=1
            ),
            Ingredient(id="sugar", name="sugar", quantity=0.5, unit="cup", grams=100),
            Ingredient(
                id="salt", name="salt", quantity=0.25, unit="tsp", grams=1.5, container_tag_id=3
            ),
            Ingredient(id="mystery", name="mystery powder", quantity=1, unit="tbsp"),
        ],
        steps=[
            Step(
                id="flour",
                order=1,
                instruction_text="Add 120 g flour",
                spoken_text="Grab the {ingredient}. We need {grams} grams.",
                action_type=ActionType.ADD,
                ingredient_refs=["flour"],
                completion=WeightReached(tolerance_pct=0.03, tolerance_abs_g=2),
                starts_timers=[TimerSpec(id="oven", label="Oven preheat", seconds=600)],
            ),
            Step(
                id="sugar",
                order=2,
                instruction_text="Add 100 g sugar",
                spoken_text="Now {grams} grams of {ingredient}.",
                action_type=ActionType.ADD,
                ingredient_refs=["sugar"],
                completion=WeightReached(),
            ),
            Step(
                id="salt",
                order=3,
                instruction_text="Add 1/4 tsp salt",
                spoken_text="Add {quantity} teaspoon of {ingredient}.",
                action_type=ActionType.ADD,
                ingredient_refs=["salt"],
                completion=WeightReached(),
            ),
            Step(
                id="mystery",
                order=4,
                instruction_text="Add 1 tbsp mystery powder",
                spoken_text="Add a tablespoon of {ingredient}.",
                action_type=ActionType.ADD,
                ingredient_refs=["mystery"],
                completion=WeightReached(),
            ),
            Step(
                id="mix",
                order=5,
                instruction_text="Mix until smooth",
                spoken_text="Mix until smooth.",
                action_type=ActionType.MIX,
                completion=MixingDone(min_seconds=10, max_seconds=60),
            ),
            Step(
                id="rest",
                order=6,
                instruction_text="Rest 30 s",
                spoken_text="Let it rest for 30 seconds.",
                action_type=ActionType.WAIT,
                completion=TimerElapsed(seconds=30, label="Resting"),
            ),
            Step(
                id="serve",
                order=7,
                instruction_text="Serve",
                spoken_text="Serve it.",
                action_type=ActionType.FINISH,
                completion=VoiceConfirm(),
            ),
        ],
        total_time_minutes=30,
        active_time_minutes=10,
    )


class Driver:
    """Feeds events into the pure engine with explicit time, checking invariants each step."""

    def __init__(self, recipe: Recipe | None = None, config: EngineConfig | None = None) -> None:
        self.state: EngineState = initial_state(recipe or make_recipe(), config)
        self.t = 0.0
        self.log: list[Action] = []
        self.last: list[Action] = []

    def at(self, t: float) -> Driver:
        """Set the time for the next event."""
        assert t >= self.t
        self.t = t
        return self

    def send(self, ev: EventBase) -> list[Action]:
        """Send an event (stamped with the driver's time)."""
        ev = ev.model_copy(update={"ts_mono": self.t})
        self.state, self.last = step(self.state, ev)
        check_invariants(self.state)
        self.log.extend(self.last)
        return self.last

    def voice(self, intent: Intent, **kw: Any) -> list[Action]:
        """Send a voice command."""
        return self.send(VoiceCommand(intent=intent, source="voice", **kw))

    def start(self) -> list[Action]:
        """Start the session."""
        return self.send(SessionStarted(recipe_id=self.state.recipe.id))


def speaks(actions: list[Action]) -> list[Speak]:
    """Speak actions only."""
    return [a for a in actions if isinstance(a, Speak)]


def said(actions: list[Action]) -> list[str]:
    """Spoken texts."""
    return [s.text for s in speaks(actions)]


def keys(actions: list[Action]) -> list[str]:
    """Speak keys."""
    return [s.key for s in speaks(actions)]


def of_type(actions: list[Action], cls: type[Any]) -> list[Any]:
    """Actions of a given class."""
    return [a for a in actions if isinstance(a, cls)]


def has_priority(actions: list[Action], p: SpeechPriority) -> bool:
    """Any Speak with priority ``p``."""
    return any(s.priority is p for s in speaks(actions))


def phase(d: Driver) -> WeightPhase | None:
    """The weight phase now (a call, so type narrowing from earlier asserts doesn't stick)."""
    return d.state.weight_phase
