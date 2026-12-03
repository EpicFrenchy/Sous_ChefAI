"""YAML scenario DSL.

A scenario = a recipe, simulator settings, a timeline of simulated *inputs*, and expected engine
*outputs*. Example::

    name: wrong_container
    recipe: test_mini
    duration: 30
    timeline:
      - {at: 0.5, voice: "let's start"}
      - {at: 2, show_tag: 2}            # sugar held up while flour is expected
      - {at: 5, show_tag: 1}
      - {at: 6, pour: {grams: 120, rate: 25}}
    expect:
      - speak: "That's sugar. Please get the flour."
        priority: correction
      - speak: "Pour it into the bowl"
      - step: sugar
      - count: {speak: "That's sugar", n: 1}

Timeline inputs (exactly one per entry): ``voice``, ``show_tag`` (+ ``show_for``), ``pour``,
``remove``, ``lift``, ``replace``, ``disconnect`` (seconds, or ``inf``), ``bump`` (grams),
``spike``, ``mix`` ({duration, converge_tau|null}), ``event`` (a raw event dict),
``say_audio`` (text spoken by the test-user TTS voice into the mic; real VAD/STT/intent,
needs ``make models``), ``audio`` (a WAV file played into the mic).

Ordered expectations (each must match after the previous one): ``speak`` (substring, optional
``priority``), ``step`` (step id shown), ``note`` (LogNote code), ``action`` (action type),
``ended`` (EndSession reason). Any of them may add ``by`` (latest time, in seconds) or
``after`` (earliest time). Global
expectations: ``no_speak`` (substring never spoken), ``count`` ({speak, n}: exact count).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

INPUT_KEYS = (
    "voice",
    "say_audio",
    "audio",
    "show_tag",
    "pour",
    "remove",
    "lift",
    "replace",
    "disconnect",
    "bump",
    "spike",
    "mix",
    "camera_lost",
    "event",
)
ORDERED_KEYS = ("speak", "step", "note", "action", "ended")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PourSpec(_M):
    """Pour or remove ``grams`` at ``rate`` g/s."""

    grams: float = Field(gt=0)
    rate: float = Field(default=25.0, gt=0)


class MixSpec(_M):
    """Mixing session for the camera simulator."""

    duration: float = Field(gt=0)
    converge_tau: float | None = 5.0


class TimelineEntry(_M):
    """One simulated input at time ``at``."""

    at: float = Field(ge=0)
    voice: str | None = None
    #: Spoken by the test-user TTS voice into the simulated mic (real VAD/STT/intent; needs models).
    say_audio: str | None = None
    #: A 16 kHz WAV file played into the simulated mic.
    audio: str | None = None
    show_tag: int | None = None
    show_for: float = 1.0
    pour: PourSpec | None = None
    remove: PourSpec | None = None
    lift: bool | None = None
    replace: bool | None = None
    disconnect: float | None = None
    bump: float | None = None
    spike: bool | None = None
    mix: MixSpec | None = None
    #: The camera delivers no frames for this many seconds.
    camera_lost: float | None = None
    event: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _one_input(self) -> TimelineEntry:
        given = [k for k in INPUT_KEYS if getattr(self, k) is not None]
        if len(given) != 1:
            raise ValueError(f"timeline entry at {self.at} needs exactly one input, got {given}")
        return self


class CountSpec(_M):
    """Exact number of utterances containing ``speak``."""

    speak: str
    n: int = Field(ge=0)


class Expectation(_M):
    """One expected output."""

    speak: str | None = None
    priority: str | None = None
    step: str | None = None
    note: str | None = None
    action: str | None = None
    ended: str | None = None
    by: float | None = None
    #: Earliest time (seconds) at which this may match.
    after: float | None = None
    no_speak: str | None = None
    count: CountSpec | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> Expectation:
        kinds = [k for k in (*ORDERED_KEYS, "no_speak", "count") if getattr(self, k) is not None]
        if len(kinds) != 1:
            raise ValueError(f"expectation needs exactly one kind, got {kinds}")
        return self

    @property
    def ordered(self) -> bool:
        """Whether this expectation is matched in sequence."""
        return self.no_speak is None and self.count is None


class Scenario(_M):
    """A full scenario."""

    name: str
    description: str = ""
    recipe: str
    seed: int = 0
    duration: float = Field(gt=0)
    tick: float = Field(default=0.1, gt=0)
    #: Weight-tracker tuning: the simulator defaults, or the real HX711 scale's.
    tracker: Literal["sim", "hx711"] = "sim"
    config: dict[str, Any] = Field(default_factory=dict)
    scale: dict[str, Any] = Field(default_factory=dict)
    containers: dict[int, str] = Field(default_factory=dict)
    timeline: list[TimelineEntry]
    expect: list[Expectation] = Field(min_length=1)
    #: Uses say_audio/audio inputs: needs downloaded STT/TTS models (skipped without them).
    requires_models: bool = False


def load_scenario(path: Path) -> Scenario:
    """Parse a scenario YAML file."""
    return Scenario.model_validate(yaml.safe_load(path.read_text()))
