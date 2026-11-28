"""Engine tunables."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EngineConfig(BaseModel):
    """Tunable engine parameters. All durations in seconds, weights in grams."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Fractions of the target at which a short spoken cue is given during a pour.
    cue_thresholds: tuple[float, ...] = (0.8, 0.95)
    #: Do not repeat the wrong-container correction for the same tag more often than this.
    wrong_container_cooldown_s: float = Field(default=10.0, ge=0)
    #: Below this target the scale is not trusted; the step falls back to VoiceConfirm.
    scale_min_reliable_g: float = Field(default=5.0, ge=0)
    #: Identical voice commands closer together than this are treated as duplicates.
    voice_debounce_s: float = Field(default=1.0, ge=0)
    #: Skip / back / stop session below this confidence need a spoken yes/no first.
    confirm_below: float = Field(default=0.75, ge=0, le=1)
    #: How long a confirmation question stays open.
    confirm_window_s: float = Field(default=8.0, gt=0)
    #: terse: one short action per utterance; detailed: adds volume measures and notes.
    verbosity: Literal["terse", "normal", "detailed"] = "normal"
    #: Rotate between equivalent phrasings so the tenth step doesn't sound like the first.
    phrase_variation: bool = True
