import importlib.util
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.domain.actions import ACTION_ADAPTER, Speak, SpeechPriority
from app.domain.conditions import (
    Composite,
    MixingDone,
    TimerElapsed,
    VoiceConfirm,
    WeightReached,
    is_satisfied,
)
from app.domain.events import EVENT_ADAPTER, Intent, TimerFired, VoiceCommand
from app.domain.recipe import ActionType, Ingredient, Recipe, Source, Step

ROOT = Path(__file__).resolve().parents[3]


def _recipe(**over: object) -> Recipe:
    base: dict[str, object] = {
        "id": "r1",
        "title": "Test",
        "canonical_key": "test",
        "servings": 2,
        "source": Source(file_name="t.json", attribution="me"),
        "ingredients": [Ingredient(id="flour", name="flour", quantity=1, unit="cup")],
        "steps": [
            Step(
                id="s1",
                order=1,
                instruction_text="Add flour",
                spoken_text="Add {grams} grams of {ingredient}.",
                action_type=ActionType.ADD,
                ingredient_refs=["flour"],
                completion=WeightReached(target_grams=120),
            )
        ],
        "total_time_minutes": 10,
        "active_time_minutes": 5,
    }
    base.update(over)
    return Recipe.model_validate(base)


def test_recipe_valid() -> None:
    assert _recipe().steps[0].completion.kind == "weight_reached"


def test_recipe_rejects_unknown_ingredient_ref() -> None:
    bad = Step(
        id="s1",
        order=1,
        instruction_text="x",
        spoken_text="x",
        action_type=ActionType.ADD,
        ingredient_refs=["sugar"],
        completion=VoiceConfirm(),
    )
    with pytest.raises(ValidationError, match="unknown ingredients"):
        _recipe(steps=[bad])


def test_recipe_rejects_bad_order() -> None:
    s = _recipe().steps[0].model_copy(update={"order": 2})
    with pytest.raises(ValidationError, match="orders"):
        _recipe(steps=[s])


def test_weight_step_requires_ingredient() -> None:
    with pytest.raises(ValidationError, match="must reference"):
        Step(
            id="s",
            order=1,
            instruction_text="x",
            spoken_text="x",
            action_type=ActionType.ADD,
            completion=WeightReached(target_grams=5),
        )


def test_tolerance() -> None:
    assert WeightReached(target_grams=100, tolerance_pct=0.05).tolerance_g() == 5
    assert WeightReached(target_grams=10, tolerance_pct=0.05, tolerance_abs_g=2).tolerance_g() == 2


def test_mixing_range_validated() -> None:
    with pytest.raises(ValidationError):
        MixingDone(min_seconds=30, max_seconds=10)


def test_composite_roundtrip_and_eval() -> None:
    c = Composite(
        mode="all",
        conditions=[
            MixingDone(max_seconds=60),
            Composite(mode="any", conditions=[VoiceConfirm(), TimerElapsed(seconds=5)]),
        ],
    )
    step = Step(
        id="s",
        order=1,
        instruction_text="x",
        spoken_text="x",
        action_type=ActionType.MIX,
        completion=c,
    )
    again = Step.model_validate_json(step.model_dump_json())
    assert again == step
    assert not is_satisfied(c, frozenset({"mixing_done"}))
    assert is_satisfied(c, frozenset({"mixing_done", "timer_elapsed"}))


def test_event_union_parses() -> None:
    ev = EVENT_ADAPTER.validate_python({"type": "timer_fired", "timer_id": "oven", "ts_mono": 3})
    assert isinstance(ev, TimerFired)
    assert ev.safety
    vc = EVENT_ADAPTER.validate_python({"type": "voice_command", "intent": "repeat"})
    assert isinstance(vc, VoiceCommand) and vc.intent is Intent.REPEAT
    assert not vc.safety


def test_action_union_roundtrip() -> None:
    a = Speak(text="hi", priority=SpeechPriority.CUE)
    assert ACTION_ADAPTER.validate_json(ACTION_ADAPTER.dump_json(a)) == a


def test_priority_order() -> None:
    p = SpeechPriority
    assert p.SAFETY > p.CORRECTION > p.INSTRUCTION > p.CUE > p.CHATTER


def test_committed_schemas_are_current() -> None:
    spec = importlib.util.spec_from_file_location(
        "export_schemas", ROOT / "scripts/export_schemas.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name, text in mod.render().items():
        path = ROOT / "docs" / "schemas" / name
        assert path.read_text() == text, f"{name} is stale: run `make schemas`"
